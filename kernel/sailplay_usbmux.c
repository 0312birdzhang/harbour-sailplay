// SPDX-License-Identifier: GPL-2.0
/*
 * sailplay_usbmux: minimal USBMUX composite function for CarPlay probing.
 *
 * Presents the Apple USBMUX device interface (EF/02/01) with bulk OUT 0x04
 * and bulk IN 0x85, and exposes both directions through /dev/sailplay%d.
 */

#include <linux/cdev.h>
#include <linux/device.h>
#include <linux/idr.h>
#include <linux/init.h>
#include <linux/kref.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/poll.h>
#include <linux/slab.h>
#include <linux/types.h>
#include <linux/uaccess.h>
#include <linux/usb/composite.h>
#include <linux/usb/gadget.h>
#include <linux/wait.h>

#define SAILPLAY_MINORS		4
#define SAILPLAY_BUF_SIZE	16384
#define SAILPLAY_CLASS		"sailplay"
#define SAILPLAY_DEV_FMT	"sailplay%d"

#define USBMUX_CLASS	0xEF
#define USBMUX_SUBCLASS	0x02
#define USBMUX_PROTOCOL	0x01

#define USBMUX_OUT_EP	0x04
#define USBMUX_IN_EP	0x85

struct sailplay_mux {
	struct usb_function_instance inst;
	struct usb_function func;
	struct kref ref;

	int minor;

	struct cdev cdev;
	dev_t dev;
	struct device *dev_node;

	struct usb_ep *in_ep;
	struct usb_ep *out_ep;
	bool eps_enabled;

	struct usb_request *in_req;
	struct usb_request *out_req;
	unsigned int rx_len;
	bool rx_ready;
	bool tx_busy;

	u8 *in_buf;
	u8 *out_buf;

	struct mutex read_mutex;
	struct mutex write_mutex;
	spinlock_t in_lock;
	spinlock_t out_lock;
	wait_queue_head_t in_wait;
	wait_queue_head_t out_wait;

	struct usb_interface_descriptor interface_desc;
	struct usb_endpoint_descriptor fs_desc[2];
	struct usb_endpoint_descriptor hs_desc[2];
	struct usb_endpoint_descriptor ss_desc[2];
	struct usb_descriptor_header *fs_descriptors[4];
	struct usb_descriptor_header *hs_descriptors[4];
	struct usb_descriptor_header *ss_descriptors[4];

	struct usb_string string_defs[2];
	struct usb_gadget_strings string_tab;
	struct usb_gadget_strings *string_tabs[2];
};

static struct class *sailplay_class;
static DEFINE_IDR(sailplay_idr);
static DEFINE_MUTEX(sailplay_idr_lock);
static dev_t sailplay_dev;

static struct sailplay_mux *to_mux(struct usb_function *f)
{
	return container_of(f, struct sailplay_mux, func);
}

static struct sailplay_mux *to_mux_inst(struct usb_function_instance *inst)
{
	return container_of(inst, struct sailplay_mux, inst);
}

static void sailplay_mux_release(struct kref *ref)
{
	struct sailplay_mux *mux = container_of(ref, struct sailplay_mux, ref);

	kfree(mux->in_buf);
	kfree(mux->out_buf);
	kfree(mux);
}

static void sailplay_complete(struct usb_ep *ep, struct usb_request *req)
{
	struct sailplay_mux *mux = req->context;
	unsigned long flags;

	if (ep == mux->out_ep) {
		/* Host -> device (OUT): completed data ready for userspace read() */
		spin_lock_irqsave(&mux->out_lock, flags);
		mux->out_req = NULL;
		if (req->status == 0) {
			mux->rx_len = min_t(unsigned int, req->actual, SAILPLAY_BUF_SIZE);
			mux->rx_ready = true;
		}
		spin_unlock_irqrestore(&mux->out_lock, flags);
		usb_ep_free_request(ep, req);
		wake_up_all(&mux->out_wait);
	} else {
		/* Device -> host (IN): userspace write() transfer finished */
		spin_lock_irqsave(&mux->in_lock, flags);
		mux->in_req = NULL;
		mux->tx_busy = false;
		spin_unlock_irqrestore(&mux->in_lock, flags);
		usb_ep_free_request(ep, req);
		wake_up_all(&mux->in_wait);
	}
}

static int sailplay_queue_out(struct sailplay_mux *mux)
{
	struct usb_request *req;
	unsigned long flags;
	int rc;

	if (!mux->out_ep || !mux->eps_enabled)
		return -ENODEV;

	req = usb_ep_alloc_request(mux->out_ep, GFP_ATOMIC);
	if (!req)
		return -ENOMEM;

	req->buf = mux->out_buf;
	req->length = SAILPLAY_BUF_SIZE;
	req->context = mux;
	req->complete = sailplay_complete;

	spin_lock_irqsave(&mux->out_lock, flags);
	if (!mux->eps_enabled || mux->out_req) {
		spin_unlock_irqrestore(&mux->out_lock, flags);
		usb_ep_free_request(mux->out_ep, req);
		return mux->eps_enabled ? -EBUSY : -ENODEV;
	}
	mux->out_req = req;
	spin_unlock_irqrestore(&mux->out_lock, flags);

	rc = usb_ep_queue(mux->out_ep, req, GFP_ATOMIC);
	if (rc) {
		spin_lock_irqsave(&mux->out_lock, flags);
		if (mux->out_req == req)
			mux->out_req = NULL;
		spin_unlock_irqrestore(&mux->out_lock, flags);
		usb_ep_free_request(mux->out_ep, req);
		return rc;
	}

	return 0;
}

static void sailplay_disable_eps(struct sailplay_mux *mux)
{
	unsigned long flags;

	if (!mux->eps_enabled)
		return;

	spin_lock_irqsave(&mux->in_lock, flags);
	spin_lock(&mux->out_lock);
	mux->eps_enabled = false;
	mux->rx_ready = false;
	mux->rx_len = 0;
	mux->tx_busy = false;
	spin_unlock(&mux->out_lock);
	spin_unlock_irqrestore(&mux->in_lock, flags);

	if (mux->in_ep)
		usb_ep_disable(mux->in_ep);
	if (mux->out_ep)
		usb_ep_disable(mux->out_ep);

	wake_up_all(&mux->in_wait);
	wake_up_all(&mux->out_wait);
}

static int sailplay_set_alt(struct usb_function *f, unsigned intf, unsigned alt)
{
	struct sailplay_mux *mux = to_mux(f);
	struct usb_composite_dev *cdev = f->config->cdev;
	int rc;

	if (alt != 0)
		return -EPROTO;

	sailplay_disable_eps(mux);

	if (!mux->in_ep || !mux->out_ep)
		return -ENODEV;

	rc = config_ep_by_speed(cdev->gadget, f, mux->in_ep);
	if (rc)
		return rc;
	rc = usb_ep_enable(mux->in_ep);
	if (rc)
		return rc;
	mux->in_ep->driver_data = mux;

	rc = config_ep_by_speed(cdev->gadget, f, mux->out_ep);
	if (rc) {
		usb_ep_disable(mux->in_ep);
		return rc;
	}
	rc = usb_ep_enable(mux->out_ep);
	if (rc) {
		usb_ep_disable(mux->in_ep);
		return rc;
	}
	mux->out_ep->driver_data = mux;
	mux->eps_enabled = true;

	rc = sailplay_queue_out(mux);
	if (rc) {
		sailplay_disable_eps(mux);
		return rc;
	}

	return 0;
}

static void sailplay_disable(struct usb_function *f)
{
	sailplay_disable_eps(to_mux(f));
}

static void sailplay_suspend(struct usb_function *f)
{
}

static void sailplay_resume(struct usb_function *f)
{
}

static int sailplay_bind(struct usb_configuration *c, struct usb_function *f)
{
	struct sailplay_mux *mux = to_mux(f);
	struct usb_ep *ep;
	int status;

	status = usb_interface_id(c, f);
	if (status < 0)
		return status;
	mux->interface_desc.bInterfaceNumber = status;

	ep = usb_ep_autoconfig(c->cdev->gadget, &mux->fs_desc[0]);
	if (!ep)
		return -ENODEV;
	mux->out_ep = ep;

	ep = usb_ep_autoconfig(c->cdev->gadget, &mux->fs_desc[1]);
	if (!ep)
		return -ENODEV;
	mux->in_ep = ep;

	status = usb_assign_descriptors(f,
		mux->fs_descriptors,
		mux->hs_descriptors,
		mux->ss_descriptors,
		NULL);
	if (status)
		return status;

	return 0;
}

static void sailplay_unbind(struct usb_configuration *c, struct usb_function *f)
{
	sailplay_disable_eps(to_mux(f));
	usb_free_all_descriptors(f);
}

static void sailplay_free_func(struct usb_function *f)
{
	struct sailplay_mux *mux = to_mux(f);

	sailplay_disable_eps(mux);
}

static void sailplay_free_inst_cfg(struct config_item *item)
{
	struct sailplay_mux *mux = container_of(to_config_group(item),
						struct sailplay_mux, inst.group);

	usb_put_function_instance(&mux->inst);
}

static void sailplay_free_inst(struct usb_function_instance *inst)
{
	struct sailplay_mux *mux = to_mux_inst(inst);

	sailplay_disable_eps(mux);
	if (mux->dev_node) {
		device_destroy(sailplay_class, mux->dev);
		mux->dev_node = NULL;
	}
	cdev_del(&mux->cdev);
	mutex_lock(&sailplay_idr_lock);
	idr_remove(&sailplay_idr, mux->minor);
	mutex_unlock(&sailplay_idr_lock);
	kref_put(&mux->ref, sailplay_mux_release);
}

static int sailplay_open(struct inode *inode, struct file *file)
{
	struct sailplay_mux *mux = container_of(inode->i_cdev, struct sailplay_mux, cdev);

	kref_get(&mux->ref);
	file->private_data = mux;
	return 0;
}

static int sailplay_release(struct inode *inode, struct file *file)
{
	struct sailplay_mux *mux = file->private_data;

	file->private_data = NULL;
	if (mux)
		kref_put(&mux->ref, sailplay_mux_release);
	return 0;
}

static ssize_t sailplay_read(struct file *file, char __user *ubuf, size_t count, loff_t *off)
{
	struct sailplay_mux *mux = file->private_data;
	unsigned long flags;
	unsigned int len;
	ssize_t rc;

	if (count > SAILPLAY_BUF_SIZE)
		count = SAILPLAY_BUF_SIZE;
	if (!count)
		return 0;

	if (mutex_lock_interruptible(&mux->read_mutex))
		return -ERESTARTSYS;

	spin_lock_irqsave(&mux->out_lock, flags);
	while (!mux->rx_ready) {
		bool enabled = mux->eps_enabled;
		spin_unlock_irqrestore(&mux->out_lock, flags);
		if (!enabled) {
			mutex_unlock(&mux->read_mutex);
			return -ENODEV;
		}
		if (file->f_flags & O_NONBLOCK) {
			mutex_unlock(&mux->read_mutex);
			return -EAGAIN;
		}
		if (wait_event_interruptible(mux->out_wait, mux->rx_ready || !mux->eps_enabled)) {
			mutex_unlock(&mux->read_mutex);
			return -ERESTARTSYS;
		}
		spin_lock_irqsave(&mux->out_lock, flags);
	}

	len = min_t(unsigned int, count, mux->rx_len);
	mux->rx_ready = false;
	mux->rx_len = 0;
	spin_unlock_irqrestore(&mux->out_lock, flags);

	rc = copy_to_user(ubuf, mux->out_buf, len) ? -EFAULT : (ssize_t)len;
	if (mux->eps_enabled)
		sailplay_queue_out(mux);

	mutex_unlock(&mux->read_mutex);
	return rc;
}

static ssize_t sailplay_write(struct file *file, const char __user *ubuf, size_t count, loff_t *off)
{
	struct sailplay_mux *mux = file->private_data;
	struct usb_request *req;
	unsigned long flags;
	unsigned int len;
	ssize_t rc;

	if (count > SAILPLAY_BUF_SIZE)
		count = SAILPLAY_BUF_SIZE;
	if (!count)
		return 0;

	if (mutex_lock_interruptible(&mux->write_mutex))
		return -ERESTARTSYS;

	spin_lock_irqsave(&mux->in_lock, flags);
	while (mux->tx_busy) {
		bool enabled = mux->eps_enabled;
		spin_unlock_irqrestore(&mux->in_lock, flags);
		if (!enabled) {
			mutex_unlock(&mux->write_mutex);
			return -ENODEV;
		}
		if (file->f_flags & O_NONBLOCK) {
			mutex_unlock(&mux->write_mutex);
			return -EAGAIN;
		}
		if (wait_event_interruptible(mux->in_wait, !mux->tx_busy || !mux->eps_enabled)) {
			mutex_unlock(&mux->write_mutex);
			return -ERESTARTSYS;
		}
		spin_lock_irqsave(&mux->in_lock, flags);
	}
	if (!mux->eps_enabled || !mux->in_ep) {
		spin_unlock_irqrestore(&mux->in_lock, flags);
		mutex_unlock(&mux->write_mutex);
		return -ENODEV;
	}
	mux->tx_busy = true;
	spin_unlock_irqrestore(&mux->in_lock, flags);

	len = count;
	if (copy_from_user(mux->in_buf, ubuf, len)) {
		rc = -EFAULT;
		goto err_busy;
	}

	req = usb_ep_alloc_request(mux->in_ep, GFP_KERNEL);
	if (!req) {
		rc = -ENOMEM;
		goto err_busy;
	}

	req->buf = mux->in_buf;
	req->length = len;
	req->context = mux;
	req->complete = sailplay_complete;

	spin_lock_irqsave(&mux->in_lock, flags);
	if (!mux->eps_enabled) {
		spin_unlock_irqrestore(&mux->in_lock, flags);
		usb_ep_free_request(mux->in_ep, req);
		rc = -ENODEV;
		goto err_busy;
	}
	mux->in_req = req;
	spin_unlock_irqrestore(&mux->in_lock, flags);

	rc = usb_ep_queue(mux->in_ep, req, GFP_KERNEL);
	if (rc) {
		spin_lock_irqsave(&mux->in_lock, flags);
		if (mux->in_req == req)
			mux->in_req = NULL;
		spin_unlock_irqrestore(&mux->in_lock, flags);
		usb_ep_free_request(mux->in_ep, req);
		goto err_busy;
	}

	mutex_unlock(&mux->write_mutex);
	return len;

err_busy:
	spin_lock_irqsave(&mux->in_lock, flags);
	mux->tx_busy = false;
	spin_unlock_irqrestore(&mux->in_lock, flags);
	wake_up_all(&mux->in_wait);
	mutex_unlock(&mux->write_mutex);
	return rc;
}

static unsigned int sailplay_poll(struct file *file, poll_table *wait)
{
	struct sailplay_mux *mux = file->private_data;
	unsigned int mask = 0;
	unsigned long flags;

	poll_wait(file, &mux->out_wait, wait);
	poll_wait(file, &mux->in_wait, wait);

	spin_lock_irqsave(&mux->out_lock, flags);
	if (mux->rx_ready)
		mask |= POLLIN | POLLRDNORM;
	spin_unlock_irqrestore(&mux->out_lock, flags);

	spin_lock_irqsave(&mux->in_lock, flags);
	if (mux->eps_enabled && !mux->tx_busy)
		mask |= POLLOUT | POLLWRNORM;
	spin_unlock_irqrestore(&mux->in_lock, flags);

	return mask;
}

static const struct file_operations sailplay_fops = {
	.owner = THIS_MODULE,
	.open = sailplay_open,
	.release = sailplay_release,
	.read = sailplay_read,
	.write = sailplay_write,
	.poll = sailplay_poll,
	.llseek = noop_llseek,
};

static struct configfs_item_operations sailplay_item_ops = {
	.release = sailplay_free_inst_cfg,
};

static struct config_item_type sailplay_type = {
	.ct_item_ops = &sailplay_item_ops,
	.ct_owner = THIS_MODULE,
};

static struct usb_function_driver sailplay_usb_func = {
	.name = "sailplay",
	.mod = THIS_MODULE,
};

static void sailplay_fill_descriptors(struct sailplay_mux *mux)
{
	mux->interface_desc.bLength = USB_DT_INTERFACE_SIZE;
	mux->interface_desc.bDescriptorType = USB_DT_INTERFACE;
	mux->interface_desc.bNumEndpoints = 2;
	mux->interface_desc.bInterfaceClass = USBMUX_CLASS;
	mux->interface_desc.bInterfaceSubClass = USBMUX_SUBCLASS;
	mux->interface_desc.bInterfaceProtocol = USBMUX_PROTOCOL;

	mux->fs_desc[0].bLength = USB_DT_ENDPOINT_SIZE;
	mux->fs_desc[0].bDescriptorType = USB_DT_ENDPOINT;
	mux->fs_desc[0].bEndpointAddress = USBMUX_OUT_EP;
	mux->fs_desc[0].bmAttributes = USB_ENDPOINT_XFER_BULK;
	mux->fs_desc[0].wMaxPacketSize = cpu_to_le16(64);

	mux->fs_desc[1].bLength = USB_DT_ENDPOINT_SIZE;
	mux->fs_desc[1].bDescriptorType = USB_DT_ENDPOINT;
	mux->fs_desc[1].bEndpointAddress = USBMUX_IN_EP;
	mux->fs_desc[1].bmAttributes = USB_ENDPOINT_XFER_BULK;
	mux->fs_desc[1].wMaxPacketSize = cpu_to_le16(64);

	mux->hs_desc[0].bLength = USB_DT_ENDPOINT_SIZE;
	mux->hs_desc[0].bDescriptorType = USB_DT_ENDPOINT;
	mux->hs_desc[0].bEndpointAddress = USBMUX_OUT_EP;
	mux->hs_desc[0].bmAttributes = USB_ENDPOINT_XFER_BULK;
	mux->hs_desc[0].wMaxPacketSize = cpu_to_le16(512);

	mux->hs_desc[1].bLength = USB_DT_ENDPOINT_SIZE;
	mux->hs_desc[1].bDescriptorType = USB_DT_ENDPOINT;
	mux->hs_desc[1].bEndpointAddress = USBMUX_IN_EP;
	mux->hs_desc[1].bmAttributes = USB_ENDPOINT_XFER_BULK;
	mux->hs_desc[1].wMaxPacketSize = cpu_to_le16(512);

	mux->ss_desc[0].bLength = USB_DT_ENDPOINT_SIZE;
	mux->ss_desc[0].bDescriptorType = USB_DT_ENDPOINT;
	mux->ss_desc[0].bEndpointAddress = USBMUX_OUT_EP;
	mux->ss_desc[0].bmAttributes = USB_ENDPOINT_XFER_BULK;
	mux->ss_desc[0].wMaxPacketSize = cpu_to_le16(1024);

	mux->ss_desc[1].bLength = USB_DT_ENDPOINT_SIZE;
	mux->ss_desc[1].bDescriptorType = USB_DT_ENDPOINT;
	mux->ss_desc[1].bEndpointAddress = USBMUX_IN_EP;
	mux->ss_desc[1].bmAttributes = USB_ENDPOINT_XFER_BULK;
	mux->ss_desc[1].wMaxPacketSize = cpu_to_le16(1024);

	mux->fs_descriptors[0] = (struct usb_descriptor_header *)&mux->interface_desc;
	mux->fs_descriptors[1] = (struct usb_descriptor_header *)&mux->fs_desc[0];
	mux->fs_descriptors[2] = (struct usb_descriptor_header *)&mux->fs_desc[1];
	mux->fs_descriptors[3] = NULL;

	mux->hs_descriptors[0] = (struct usb_descriptor_header *)&mux->interface_desc;
	mux->hs_descriptors[1] = (struct usb_descriptor_header *)&mux->hs_desc[0];
	mux->hs_descriptors[2] = (struct usb_descriptor_header *)&mux->hs_desc[1];
	mux->hs_descriptors[3] = NULL;

	mux->ss_descriptors[0] = (struct usb_descriptor_header *)&mux->interface_desc;
	mux->ss_descriptors[1] = (struct usb_descriptor_header *)&mux->ss_desc[0];
	mux->ss_descriptors[2] = (struct usb_descriptor_header *)&mux->ss_desc[1];
	mux->ss_descriptors[3] = NULL;
}

static struct usb_function_instance *sailplay_alloc_inst(void)
{
	struct sailplay_mux *mux;
	int minor;
	dev_t dev;
	int rc;

	mux = kzalloc(sizeof(*mux), GFP_KERNEL);
	if (!mux)
		return ERR_PTR(-ENOMEM);

	sailplay_fill_descriptors(mux);

	mux->string_defs[0].id = 0;
	mux->string_defs[0].s = "USBMUX";
	mux->string_defs[1].id = 0;
	mux->string_defs[1].s = NULL;
	mux->string_tab.language = 0x0409;
	mux->string_tab.strings = mux->string_defs;
	mux->string_tabs[0] = &mux->string_tab;
	mux->string_tabs[1] = NULL;

	mutex_lock(&sailplay_idr_lock);
	minor = idr_alloc(&sailplay_idr, mux, 0, SAILPLAY_MINORS - 1, GFP_KERNEL);
	mutex_unlock(&sailplay_idr_lock);
	if (minor < 0) {
		rc = minor;
		goto err_free_mux;
	}
	mux->minor = minor;

	kref_init(&mux->ref);
	mutex_init(&mux->read_mutex);
	mutex_init(&mux->write_mutex);
	spin_lock_init(&mux->in_lock);
	spin_lock_init(&mux->out_lock);
	init_waitqueue_head(&mux->in_wait);
	init_waitqueue_head(&mux->out_wait);

	mux->in_buf = kmalloc(SAILPLAY_BUF_SIZE, GFP_KERNEL);
	if (!mux->in_buf) {
		rc = -ENOMEM;
		goto err_idr;
	}
	mux->out_buf = kmalloc(SAILPLAY_BUF_SIZE, GFP_KERNEL);
	if (!mux->out_buf) {
		rc = -ENOMEM;
		goto err_in_buf;
	}

	cdev_init(&mux->cdev, &sailplay_fops);
	dev = MKDEV(MAJOR(sailplay_dev), minor);
	rc = cdev_add(&mux->cdev, dev, 1);
	if (rc)
		goto err_out_buf;
	mux->dev = dev;

	mux->dev_node = device_create(sailplay_class, NULL, dev, mux, SAILPLAY_DEV_FMT, minor);
	if (IS_ERR(mux->dev_node)) {
		rc = PTR_ERR(mux->dev_node);
		mux->dev_node = NULL;
		goto err_cdev;
	}

	config_group_init_type_name(&mux->inst.group, "", &sailplay_type);
	mux->inst.fd = &sailplay_usb_func;
	mux->inst.free_func_inst = sailplay_free_inst;

	return &mux->inst;

err_cdev:
	cdev_del(&mux->cdev);
err_out_buf:
	kfree(mux->out_buf);
err_in_buf:
	kfree(mux->in_buf);
err_idr:
	mutex_lock(&sailplay_idr_lock);
	idr_remove(&sailplay_idr, minor);
	mutex_unlock(&sailplay_idr_lock);
err_free_mux:
	kfree(mux);
	return ERR_PTR(rc);
}

static struct usb_function *sailplay_alloc_func(struct usb_function_instance *inst)
{
	struct sailplay_mux *mux = to_mux_inst(inst);

	mux->func.name = sailplay_usb_func.name;
	mux->func.strings = mux->string_tabs;
	mux->func.bind = sailplay_bind;
	mux->func.unbind = sailplay_unbind;
	mux->func.set_alt = sailplay_set_alt;
	mux->func.disable = sailplay_disable;
	mux->func.suspend = sailplay_suspend;
	mux->func.resume = sailplay_resume;
	mux->func.free_func = sailplay_free_func;
	mux->func.mod = THIS_MODULE;

	return &mux->func;
}

static int __init sailplay_usbmux_init(void)
{
	int rc;

	sailplay_class = class_create(THIS_MODULE, SAILPLAY_CLASS);
	if (IS_ERR(sailplay_class))
		return PTR_ERR(sailplay_class);

	rc = alloc_chrdev_region(&sailplay_dev, 0, SAILPLAY_MINORS, SAILPLAY_CLASS);
	if (rc)
		goto err_class;

	sailplay_usb_func.alloc_inst = sailplay_alloc_inst;
	sailplay_usb_func.alloc_func = sailplay_alloc_func;

	return usb_function_register(&sailplay_usb_func);
err_class:
	class_destroy(sailplay_class);
	sailplay_class = NULL;
	return rc;
}

static void __exit sailplay_usbmux_exit(void)
{
	usb_function_unregister(&sailplay_usb_func);
	idr_destroy(&sailplay_idr);
	unregister_chrdev_region(sailplay_dev, SAILPLAY_MINORS);
	class_destroy(sailplay_class);
}

module_init(sailplay_usbmux_init);
module_exit(sailplay_usbmux_exit);
MODULE_LICENSE("GPL v2");
MODULE_DESCRIPTION("Minimal USBMUX function for CarPlay probing");
