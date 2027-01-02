/*
 * harbour-imira — imira-comp: the convergence compositor.
 *
 * A second, virtual screen for the TV. Runs its own Wayland socket
 * (imira-comp-0); apps launched onto it render here instead of lipstick —
 * the phone UI stays untouched. The scene (currently: every mapped surface
 * as a centered window on a dark desktop) is rendered offscreen at the cast
 * resolution via QQuickRenderControl, read back as RGBA and published in a
 * shared-memory frame buffer that imira-castd (--input shm) encodes and
 * streams. Milestone 1: windows show up; input & window management follow.
 *
 * Frame handoff protocol (/dev/shm/imira-comp-fb):
 *   header { u32 magic 'ICF1', u32 seq, u32 width, u32 height }
 *   followed by width*height*4 RGBA bytes.
 *   Writer: seq -> odd (writing), memcpy, seq -> even (done).
 *   Reader: copy while seq is even, re-check seq afterwards, else retry.
 */
#include <cerrno>
#include <csignal>
#include <cstdio>
#include <cstring>
#include <dirent.h>
#include <fcntl.h>
#include <linux/input.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/stat.h>
#include <unistd.h>

#include <functional>

#include <QDateTime>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QFileSystemWatcher>
#include <QHash>
#include <QImage>
#include <QProcess>
#include <QSettings>

#include <QGuiApplication>
#include <QOffscreenSurface>
#include <QOpenGLContext>
#include <QOpenGLFramebufferObject>
#include <QOpenGLFunctions>
#include <QPainter>
#include <QQuickItem>
#include <QPointer>
#include <QRegion>
#include <QQuickPaintedItem>
#include <QQuickRenderControl>
#include <QQuickWindow>
#include <QSocketNotifier>
#include <QTimer>
#include <QVector>

#include <QWaylandClient>
#include <QWaylandInputDevice>
#include <QWaylandQuickCompositor>
#include <QWaylandQuickSurface>
#include <QWaylandSurfaceItem>
#include <QWaylandOutput>
#include <wayland-server-core.h>
#include <wayland-server-protocol.h>

namespace {

volatile sig_atomic_t g_stopRequested = 0;

void requestStop(int)
{
    g_stopRequested = 1;
}

struct ShmHeader {
    quint32 magic;
    quint32 seq;
    quint32 width;
    quint32 height;
};
constexpr quint32 kMagic = 0x31464349; // "ICF1"
const char *kShmName = "/imira-comp-fb";

} // namespace

class Compositor;

// The dock: a bottom bar with launchable apps, rendered by the compositor
// itself (it is scene furniture, not a Wayland client). Clicking an icon
// starts the app — or, if its window already exists, restores and raises
// it: the dock doubles as the task bar.
class DockItem : public QQuickPaintedItem
{
public:
    static constexpr int kHeight = 48;

    struct App {
        QString id;
        QString name;
        QString exec;
        QImage icon;
        QRectF rect;
    };

    DockItem(QQuickItem *parent, int screenW, int screenH)
        : QQuickPaintedItem(parent)
    {
        setSize(QSizeF(screenW, kHeight));
        setPosition(QPointF(0, screenH - kHeight));
        setZ(9000);
        loadApps();
        // The selection page in the phone app writes the user config; pick
        // up changes live so the dock follows without a cast restart.
        auto *reload = new QTimer(this);
        QObject::connect(reload, &QTimer::timeout, [this]() {
            const QDateTime m =
                QFileInfo(userConfigPath()).lastModified();
            if (m != m_configStamp) {
                m_configStamp = m;
                m_apps.clear();
                loadApps();
                update();
            }
        });
        reload->start(3000);
        m_configStamp = QFileInfo(userConfigPath()).lastModified();
    }

    static QString userConfigPath()
    {
        return QDir::homePath()
               + QStringLiteral("/.config/imira/tv-apps");
    }

    void setCompositor(Compositor *comp) { m_comp = comp; }

    // Scene coordinates; true if the click was ours.
    bool handleClick(const QPointF &scenePos)
    {
        const QPointF p = scenePos - position();
        if (p.y() < 0)
            return false;
        for (const App &app : m_apps) {
            if (app.rect.contains(p)) {
                if (!activateExisting(app))
                    launch(app);
                return true;
            }
        }
        return true;            // clicks on empty dock stay in the dock
    }

    bool isRunning(const App &app) const;
    bool activateExisting(const App &app);

    void paint(QPainter *p) override
    {
        p->fillRect(boundingRect(), QColor(0, 0, 0, 180));
        p->setPen(QPen(QColor(255, 255, 255, 60), 1));
        p->drawLine(0, 0, width(), 0);
        for (const App &app : m_apps) {
            if (!app.icon.isNull()) {
                p->drawImage(app.rect.toRect(), app.icon);
            } else {
                p->setPen(Qt::white);
                p->drawRect(app.rect);
                p->drawText(app.rect, Qt::AlignCenter,
                            app.name.left(1).toUpper());
            }
            if (isRunning(app)) {   // the task-bar dot
                p->setPen(Qt::NoPen);
                p->setBrush(QColor(60, 200, 255));
                p->drawEllipse(QPointF(app.rect.center().x(),
                                       height() - 3), 2.5, 2.5);
            }
        }
    }

private:
    void loadApps()
    {
        // Which apps belong on the TV: /etc/imira/tv-apps (one .desktop
        // basename per line) or a sensible default set. Convergence is for
        // calendar, mail, notes, browsing — not for mirroring the settings.
        QStringList ids;
        QFile cfg(userConfigPath());
        if (!cfg.exists())
            cfg.setFileName(QStringLiteral("/etc/imira/tv-apps"));
        if (cfg.open(QIODevice::ReadOnly | QIODevice::Text)) {
            while (!cfg.atEnd()) {
                const QString line =
                    QString::fromUtf8(cfg.readLine()).trimmed();
                if (!line.isEmpty() && !line.startsWith(QLatin1Char('#')))
                    ids << line;
            }
        }
        if (ids.isEmpty())
            ids << QStringLiteral("jolla-calendar")
                << QStringLiteral("jolla-notes")
                << QStringLiteral("jolla-email")
                << QStringLiteral("sailfish-office")
                << QStringLiteral("sailfish-browser")
                << QStringLiteral("jolla-gallery");

        qreal x = 12;
        for (const QString &id : ids) {
            QString name, iconName, exec;
            if (!parseDesktop(id, &name, &iconName, &exec))
                continue;
            App app;
            app.id = id;
            app.name = name;
            app.exec = exec;
            app.icon = loadIcon(iconName);
            app.rect = QRectF(x, (kHeight - 40) / 2.0, 40, 40);
            x += 40 + 12;
            m_apps.append(app);
        }
        fprintf(stderr, "imira-comp: dock with %d apps\n", m_apps.count());
    }

    bool parseDesktop(const QString &id, QString *name, QString *icon,
                      QString *exec)
    {
        QFile f(QStringLiteral("/usr/share/applications/") + id
                + QStringLiteral(".desktop"));
        if (!f.open(QIODevice::ReadOnly | QIODevice::Text))
            return false;
        while (!f.atEnd()) {
            const QString line = QString::fromUtf8(f.readLine()).trimmed();
            if (line.startsWith(QLatin1String("Name=")))
                *name = line.mid(5);
            else if (line.startsWith(QLatin1String("Icon=")))
                *icon = line.mid(5);
            else if (line.startsWith(QLatin1String("Exec=")) && exec->isEmpty())
                *exec = line.mid(5);
        }
        if (exec->isEmpty())
            return false;
        // Exec lines come as "app %u", "sailjail -p x /usr/bin/app" or
        // "invoker --type=y /usr/bin/app". We always want the plain binary:
        // sandboxing/boosting would wire the app to lipstick, not to us.
        const QStringList parts = exec->split(QLatin1Char(' '),
                                              QString::SkipEmptyParts);
        QString binary = parts.value(0);
        for (int i = parts.count() - 1; i > 0; --i) {
            if (parts.at(i).startsWith(QLatin1Char('/'))) {
                binary = parts.at(i);
                break;
            }
        }
        *exec = binary;
        return !binary.isEmpty() && !binary.contains(QLatin1String("invoker"))
               ? true
               : !binary.isEmpty();
    }

    QImage loadIcon(const QString &iconName)
    {
        if (iconName.startsWith(QLatin1Char('/')))
            return QImage(iconName);
        const QStringList sizes = { QStringLiteral("86x86"),
                                    QStringLiteral("128x128"),
                                    QStringLiteral("108x108"),
                                    QStringLiteral("172x172") };
        for (const QString &s : sizes) {
            const QString p = QStringLiteral("/usr/share/icons/hicolor/") + s
                              + QStringLiteral("/apps/") + iconName
                              + QStringLiteral(".png");
            QImage img(p);
            if (!img.isNull())
                return img;
        }
        // System apps keep their launcher icons inside the ambience theme.
        QDir theme(QStringLiteral("/usr/share/themes/sailfish-default/silica"));
        for (const QString &z : theme.entryList(
                 QStringList() << QStringLiteral("z*"), QDir::Dirs)) {
            QImage img(theme.filePath(z) + QStringLiteral("/icons/")
                       + iconName + QStringLiteral(".png"));
            if (!img.isNull())
                return img;
        }
        return QImage();
    }

    // One instance per app: Sailfish apps are single-instance by design;
    // a second direct start deadlocks on the first one's locks.
    bool alreadyRunning(const QString &exec) const
    {
        const QByteArray comm =
            exec.section(QLatin1Char('/'), -1).left(15).toUtf8();
        QDir proc(QStringLiteral("/proc"));
        for (const QString &pid : proc.entryList(QDir::Dirs)) {
            if (pid.at(0).isDigit()) {
                QFile f(QStringLiteral("/proc/") + pid
                        + QStringLiteral("/comm"));
                if (f.open(QIODevice::ReadOnly)
                        && f.readAll().trimmed() == comm)
                    return true;
            }
        }
        return false;
    }

    // Per-app launch environment for the TV. Some apps need desktop-mode
    // settings without touching their phone behaviour — fingerterm e.g.
    // draws its own on-screen keyboard unless its config says otherwise,
    // so it gets a separate config tree via XDG_CONFIG_HOME. Config:
    // ~/.config/imira/tv-app-env (fallback /etc/imira/tv-app-env), one
    // line per app: "<desktop-id> VAR=value [VAR=value …]".
    QString extraEnvFor(const QString &id) const
    {
        QFile f(QDir::homePath()
                + QStringLiteral("/.config/imira/tv-app-env"));
        if (!f.exists())
            f.setFileName(QStringLiteral("/etc/imira/tv-app-env"));
        if (!f.open(QIODevice::ReadOnly | QIODevice::Text))
            return QString();
        while (!f.atEnd()) {
            const QString line = QString::fromUtf8(f.readLine()).trimmed();
            if (line.isEmpty() || line.startsWith(QLatin1Char('#')))
                continue;
            const QStringList parts =
                line.split(QLatin1Char(' '), QString::SkipEmptyParts);
            if (parts.value(0) != id)
                continue;
            QStringList env;
            for (int i = 1; i < parts.count(); ++i)
                if (parts.at(i).contains(QLatin1Char('=')))
                    env << parts.at(i);
            return env.join(QLatin1Char(' '));
        }
        return QString();
    }

    void launch(const App &app)
    {
        if (alreadyRunning(app.exec)) {
            fprintf(stderr, "imira-comp: %s already running\n",
                    qPrintable(app.name));
            return;
        }
        fprintf(stderr, "imira-comp: launching %s (%s)\n",
                qPrintable(app.name), qPrintable(app.exec));
        // Env that a TV app needs; everything else is inherited from us.
        // Use the display-scoped Maliit peer, never the phone keyboard.
        QStringList envArgs;
        envArgs << QStringLiteral("QT_QPA_PLATFORM=wayland")
                << QStringLiteral("WAYLAND_DISPLAY=imira-comp-0")
                << QStringLiteral("QT_IM_MODULE=Maliit")
                << QStringLiteral("MALIIT_SERVER_ADDRESS=unix:path=/run/user/100000/sailplay-maliit/socket")
                << QStringLiteral("DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/100000/dbus/user_bus_socket");
        const QString extra = extraEnvFor(app.id);
        if (!extra.isEmpty()) {
            const QStringList pairs = extra.split(QLatin1Char(' '), QString::SkipEmptyParts);
            for (const QString &pair : pairs) {
                if (pair.contains(QLatin1Char('=')))
                    envArgs << pair;
            }
        }
        QStringList argv;
        QString current;
        bool inSingle = false, inDouble = false, escaped = false;
        for (int i = 0; i < app.exec.size(); ++i) {
            const QChar c = app.exec.at(i);
            if (escaped) { current.append(c); escaped = false; }
            else if (c == QLatin1Char('\\') && !inSingle) { escaped = true; }
            else if (c == QLatin1Char('\'') && !inDouble) { inSingle = !inSingle; }
            else if (c == QLatin1Char('"') && !inSingle) { inDouble = !inDouble; }
            else if (c.isSpace() && !inSingle && !inDouble) {
                if (!current.isEmpty()) { argv.append(current); current.clear(); }
            } else { current.append(c); }
        }
        if (!current.isEmpty()) argv.append(current);
        if (argv.isEmpty()) return;
        envArgs << QStringLiteral("--") << argv;
        QProcess::startDetached(QStringLiteral("/usr/bin/env"), envArgs);
    }

    QVector<App> m_apps;
    QDateTime m_configStamp;
    Compositor *m_comp = nullptr;

    friend class Compositor;
};

// A window on the TV desktop: title bar (drag to move, buttons to
// maximize/close) with the client surface below it.
class WindowChrome : public QQuickPaintedItem
{
public:
    static constexpr int kTitle = 32;

    WindowChrome(QQuickItem *parent, QWaylandSurfaceItem *item,
                 const QString &title)
        : QQuickPaintedItem(parent), m_item(item), m_title(title)
    {
        m_item->setParentItem(this);
        m_item->setPosition(QPointF(0, kTitle));
        syncToSurface();
    }

    void syncToSurface()
    {
        const QSize s = m_item->surface()->size();
        if (s.isEmpty())
            return;
        m_item->setSize(QSizeF(s));
        // Fixed-orientation apps (games!) draw rotated into their buffer
        // and announce it; the compositor has to undo that on screen.
        // Only compensate when the buffer SHAPE contradicts the announced
        // orientation: a fixed-orientation game draws sideways into a
        // portrait buffer (rotate!), while a Silica app in our landscape
        // window lays itself out correctly and merely reports its internal
        // orientation state (leave it alone — the 3DM file dialog came out
        // upside down when we rotated regardless). The heuristic still
        // guesses wrong for some dialogs, so the title bar has a rotate
        // button: rotOverride wins over the guess.
        int rot = rotOverride;
        if (rot < 0) {
            const bool portraitBuf = s.height() > s.width();
            switch (m_item->surface()->contentOrientation()) {
            case Qt::LandscapeOrientation:         rot = portraitBuf ? 90 : 0;  break;
            case Qt::InvertedPortraitOrientation:  rot = 180; break;
            case Qt::InvertedLandscapeOrientation: rot = portraitBuf ? 270 : 0; break;
            default:                               rot = 0;   break;
            }
        }
        m_item->setTransformOrigin(QQuickItem::Center);
        m_item->setRotation(rot);
        const bool swap = (rot == 90 || rot == 270);
        const qreal bw = swap ? s.height() : s.width();
        const qreal bh = swap ? s.width() : s.height();
        // The frame follows the user, not the client: userSize (set by
        // resize drag / maximize / clamping) fixes the frame, and the
        // (rotated) buffer is fitted into it aspect-preserving. Clients
        // that honour our size requests land at scale 1; clients with a
        // fixed surface (TilEm's calculator!) get scaled, never cropped.
        if (userSize.isEmpty()) {
            setSize(QSizeF(bw, bh + kTitle));
        } else if (zoomMode) {
            // Zoom mode: the frame snaps to the buffer's aspect ratio —
            // no letterbox bars, the content IS the window.
            const qreal s = qMin(userSize.width() / bw,
                                 (userSize.height() - kTitle) / bh);
            setSize(QSizeF(bw * s, bh * s + kTitle));
        } else {
            setSize(userSize);
        }
        const qreal cw = width();
        const qreal ch = height() - kTitle;
        const qreal scale = qMin(cw / bw, ch / bh);
        m_item->setScale(scale);
        // Scale and rotation pivot on the item's center: place the raw
        // buffer so its center sits at the content-area center.
        m_item->setPosition(QPointF((cw - s.width()) / 2.0,
                                    kTitle + (ch - s.height()) / 2.0));
        fprintf(stderr,
                "imira-comp: sync '%s' %dx%d orient=%d rot=%d scale=%.2f yInv=%d\n",
                qPrintable(m_item->surface()->title()), s.width(),
                s.height(), (int)m_item->surface()->contentOrientation(),
                rot, scale, m_item->isYInverted());
        update();
    }

    // One click = the window content turns 90° clockwise — the escape
    // hatch for windows where the orientation heuristic guesses wrong
    // (3DM viewer's file dialog). Four clicks come full circle.
    void cycleRotation()
    {
        rotOverride = ((rotOverride < 0 ? (int)m_item->rotation()
                                        : rotOverride) + 90) % 360;
        syncToSurface();
    }

    // Zoom mode: for apps that break when asked to relayout (games lay
    // out for the phone screen and crop; TilEm letterboxes internally —
    // double bars). On: send the app back to its phone-native geometry
    // once, then never ask again — the compositor only zooms, and the
    // frame follows the content's aspect. Off: ask it to relayout into
    // the current frame (fit mode, the default).
    void toggleZoom()
    {
        zoomMode = !zoomMode;
        if (zoomMode) {
            // Respect the app's orientation: a landscape-only game
            // (Machines vs. Machines) must not be forced into portrait.
            const QSize s = m_item->surface()->size();
            m_item->surface()->requestSize(s.width() > s.height()
                                               ? QSize(960, 540)
                                               : QSize(540, 960));
        } else
            m_item->surface()->requestSize(
                QSize((int)width(), (int)height() - kTitle));
        syncToSurface();
    }

    void setTitle(const QString &t) { m_title = t; update(); }

    QWaylandSurfaceItem *surfaceItem() const { return m_item; }

    // Hit areas in chrome-local coordinates.
    bool inTitle(const QPointF &p) const
    {
        return p.y() >= 0 && p.y() < kTitle;
    }
    bool inClose(const QPointF &p) const
    {
        return QRectF(width() - kTitle, 0, kTitle, kTitle).contains(p);
    }
    bool inMaximize(const QPointF &p) const
    {
        return QRectF(width() - 2 * kTitle, 0, kTitle, kTitle).contains(p);
    }
    bool inMinimize(const QPointF &p) const
    {
        return QRectF(width() - 3 * kTitle, 0, kTitle, kTitle).contains(p);
    }
    bool inRotate(const QPointF &p) const
    {
        return QRectF(width() - 4 * kTitle, 0, kTitle, kTitle).contains(p);
    }
    bool inZoom(const QPointF &p) const
    {
        return QRectF(width() - 5 * kTitle, 0, kTitle, kTitle).contains(p);
    }
    // Resizable from every non-title edge, like a real desktop — the old
    // corner-only grip was invisible on dark content (TilEm) and tiny on a
    // TV. Returns the edge mask under p; 0 = not a resize zone.
    enum ResizeEdge { EdgeLeft = 1, EdgeRight = 2, EdgeBottom = 4,
                      EdgeTop = 8 };
    int resizeEdgesAt(const QPointF &p) const
    {
        // Top-left corner of the title bar: diagonal resize (the right
        // corner belongs to the buttons).
        if (QRectF(0, 0, 26, kTitle).contains(p))
            return EdgeLeft | EdgeTop;
        if (p.y() < kTitle)
            return 0;           // rest of the title bar: move & buttons
        int e = 0;
        const qreal band = 12;
        if (p.x() < band)                 e |= EdgeLeft;
        if (p.x() > width() - band)       e |= EdgeRight;
        if (p.y() > height() - band)      e |= EdgeBottom;
        if (QRectF(width() - 26, height() - 26, 26, 26).contains(p))
            e |= EdgeRight | EdgeBottom;  // the classic corner grip
        return e;
    }

    bool minimized = false;
    bool maximized = false;
    QRectF restoreGeometry;
    QSizeF userSize;        // empty = the frame follows the buffer
    int rotOverride = -1;   // -1 = heuristic, else 0/90/180/270
    bool zoomMode = false;  // true = never ask the app to relayout

    void paint(QPainter *p) override
    {
        p->setRenderHint(QPainter::Antialiasing);
        // Opaque backdrop behind the client: Silica apps render translucent
        // (lipstick puts the ambience wallpaper behind them); without this
        // the windows shine through each other.
        QLinearGradient bg(0, kTitle, 0, height());
        bg.setColorAt(0.0, QColor(24, 34, 46));
        bg.setColorAt(1.0, QColor(10, 14, 20));
        p->fillRect(QRectF(0, kTitle, width(), height() - kTitle), bg);
        // Title bar
        p->fillRect(QRectF(0, 0, width(), kTitle), QColor(28, 40, 54, 255));
        p->setPen(QColor(255, 255, 255, 220));
        QFont f = p->font();
        f.setPixelSize(16);
        p->setFont(f);
        p->drawText(QRectF(32, 0, width() - 5 * kTitle - 36, kTitle),
                    Qt::AlignVCenter | Qt::AlignLeft, m_title);
        // Zoom toggle: a magnifier; filled when zoom mode is on
        const qreal zx = width() - 5 * kTitle;
        p->setPen(QPen(QColor(255, 255, 255, 200), 2));
        p->setBrush(zoomMode ? QBrush(QColor(255, 255, 255, 120))
                             : Qt::NoBrush);
        p->drawEllipse(QPointF(zx + 14, 14), 6, 6);
        p->drawLine(QPointF(zx + 18.5, 18.5),
                    QPointF(zx + kTitle - 8, kTitle - 8));
        // Top-left resize grip: diagonals mirroring the bottom-right one
        p->setPen(QPen(QColor(255, 255, 255, 220), 2));
        p->drawLine(QPointF(4, 20), QPointF(20, 4));
        p->drawLine(QPointF(4, 14), QPointF(14, 4));
        p->drawLine(QPointF(4, 8), QPointF(8, 4));
        // Rotate: an open circle (per-window rotation override)
        const qreal rx = width() - 4 * kTitle;
        p->setPen(QPen(QColor(255, 255, 255, 200), 2));
        p->setBrush(Qt::NoBrush);
        p->drawArc(QRectF(rx + 9, 9, kTitle - 18, kTitle - 18),
                   45 * 16, 270 * 16);
        // Minimize: a dash
        const qreal mnx = width() - 3 * kTitle;
        p->setPen(QPen(QColor(255, 255, 255, 200), 2));
        p->drawLine(QPointF(mnx + 10, kTitle - 12),
                    QPointF(mnx + kTitle - 10, kTitle - 12));
        // Maximize: a small square
        const qreal mx = width() - 2 * kTitle;
        p->setPen(QPen(QColor(255, 255, 255, 200), 2));
        p->setBrush(Qt::NoBrush);
        p->drawRect(QRectF(mx + 10, 10, kTitle - 20, kTitle - 20));
        // Close: an X
        const qreal cx = width() - kTitle;
        p->drawLine(QPointF(cx + 10, 10), QPointF(cx + kTitle - 10, kTitle - 10));
        p->drawLine(QPointF(cx + kTitle - 10, 10), QPointF(cx + 10, kTitle - 10));
        // Window border: makes the grabbable edges visible at TV distance.
        p->setPen(QPen(QColor(255, 255, 255, 110), 1));
        p->setBrush(Qt::NoBrush);
        p->drawRect(QRectF(0.5, 0.5, width() - 1, height() - 1));
        // Little pills at the edge centers: the resize zones, made visible.
        p->setPen(Qt::NoPen);
        p->setBrush(QColor(255, 255, 255, 90));
        p->drawRoundedRect(QRectF(2, height() / 2 - 18, 4, 36), 2, 2);
        p->drawRoundedRect(
            QRectF(width() - 6, height() / 2 - 18, 4, 36), 2, 2);
        p->drawRoundedRect(
            QRectF(width() / 2 - 18, height() - 6, 36, 4), 2, 2);
        // Resize grip: three diagonals in the bottom-right corner
        p->setPen(QPen(QColor(255, 255, 255, 220), 2));
        p->drawLine(QPointF(width() - 20, height() - 4),
                    QPointF(width() - 4, height() - 20));
        p->drawLine(QPointF(width() - 14, height() - 4),
                    QPointF(width() - 4, height() - 14));
        p->drawLine(QPointF(width() - 8, height() - 4),
                    QPointF(width() - 4, height() - 8));
    }

private:
    QWaylandSurfaceItem *m_item;
    QString m_title;
};

// The TV cursor — drawn by us, the clients never see a system cursor.
class CursorItem : public QQuickPaintedItem
{
public:
    CursorItem(QQuickItem *parent) : QQuickPaintedItem(parent)
    {
        setSize(QSizeF(22, 30));
        setZ(10000);
        setVisible(false);   // car-UI is touch-driven; no pointer arrow
    }
    void paint(QPainter *p) override
    {
        static const QPointF arrow[7] = {
            {0, 0}, {0, 24}, {6, 18}, {10, 28}, {14, 26}, {10, 16}, {18, 16},
        };
        p->setRenderHint(QPainter::Antialiasing);
        p->setPen(QPen(Qt::black, 1.5));
        p->setBrush(Qt::white);
        p->drawPolygon(arrow, 7);
    }
};

// Behind each projected app: the active ambience's app background, the
// same image lipstick draws behind apps on the phone. Silica pages are
// translucent by design; without it the car shell shows through and a
// light-on-dark ambience turns white-on-white over a light car theme.
class AppBackdrop : public QQuickPaintedItem
{
public:
    explicit AppBackdrop(QQuickItem *parent) : QQuickPaintedItem(parent)
    {
        setAcceptedMouseButtons(Qt::NoButton);
        items().append(this);
    }
    ~AppBackdrop() override { items().removeAll(this); }

    void paint(QPainter *p) override
    {
        const QRectF r = boundingRect();
        p->fillRect(r, fallback());
        const QImage &img = image();
        if (img.isNull())
            return;
        // Fill the viewport, cropping the portrait wallpaper as needed.
        QSizeF size = QSizeF(img.size());
        size.scale(r.size(), Qt::KeepAspectRatioByExpanding);
        p->drawImage(QRectF((r.width() - size.width()) / 2,
                            (r.height() - size.height()) / 2,
                            size.width(), size.height()), img);
    }

    // Re-read the ambience when the dconf database changes.
    static void refresh()
    {
        const QDateTime stamp = QFileInfo(QDir::homePath()
            + QStringLiteral("/.config/dconf/user")).lastModified();
        static QDateTime last;
        static bool loaded = false;
        if (loaded && stamp == last)
            return;
        loaded = true;
        last = stamp;
        const QString scheme = dconfRead(QStringLiteral("/desktop/jolla/theme/color_scheme"));
        fallback() = scheme == QLatin1String("1") ? QColor(236, 240, 245)
                                                  : QColor(10, 14, 20);
        QString path = dconfRead(QStringLiteral(
            "/desktop/jolla/background/portrait/app_picture_filename"));
        if (path.size() >= 2 && path.startsWith(QLatin1Char('\'')) && path.endsWith(QLatin1Char('\'')))
            path = path.mid(1, path.size() - 2);
        static QString lastPath;
        if (path != lastPath) {
            lastPath = path;
            QImage img(path);
            // The image is only ever a blurred background; keep it small.
            if (!img.isNull() && img.height() > 1080)
                img = img.scaledToHeight(1080, Qt::SmoothTransformation);
            image() = img;
            fprintf(stderr, "imira-comp: app backdrop %s scheme=%s\n",
                    img.isNull() ? "none" : qPrintable(path), qPrintable(scheme));
        }
        for (AppBackdrop *item : items())
            item->update();
    }

private:
    static QString dconfRead(const QString &key)
    {
        QProcess dconf;
        dconf.start(QStringLiteral("dconf"), QStringList() << QStringLiteral("read") << key);
        if (!dconf.waitForFinished(1000) || dconf.exitCode() != 0)
            return QString();
        return QString::fromUtf8(dconf.readAllStandardOutput()).trimmed();
    }
    static QImage &image() { static QImage img; return img; }
    static QColor &fallback() { static QColor color(10, 14, 20); return color; }
    static QList<AppBackdrop *> &items() { static QList<AppBackdrop *> list; return list; }
};

class Compositor : public QWaylandQuickCompositor
{
public:
    Compositor(QQuickWindow *window, int width, int height)
        : QWaylandQuickCompositor("imira-comp-0")
        , m_window(window)
        , m_width(width)
        , m_height(height)
    {
        addDefaultShell();
        createOutput(window, QStringLiteral("imira"),
                     QStringLiteral("virtual-tv"));
        primaryOutput()->setGeometry(QRect(0, 0, width, height));
        // Hard-clipped app viewport: even a stale/ignored 1920-wide buffer
        // cannot draw outside the 1780px content area.
        m_contentRoot = new QQuickItem(m_window->contentItem());
        kDockW = qRound(140.0 * qMin(width / (height > width ? 900.0 : 1920.0), height / 720.0));
        m_contentRoot->setClip(true);
        m_contentRoot->setZ(1);
        const QString capsPath = QStringLiteral("/run/sailplay-display.ini");
        auto *watcher = new QFileSystemWatcher(&m_surfaceCallbacks);
        if (QFileInfo::exists(capsPath)) watcher->addPath(capsPath);
        QObject::connect(watcher, &QFileSystemWatcher::fileChanged, &m_surfaceCallbacks,
                         [this, watcher](const QString &path) {
            // The publisher atomically replaces the file, which removes the old watch.
            if (QFileInfo::exists(path) && !watcher->files().contains(path)) watcher->addPath(path);
            loadSafeArea();
        });
        loadSafeArea();
    }

    double computeUiScale(int width, int height, int physW, int physH) const
    {
        const bool portrait = height > width;
        const bool hasPhys = physW >= 50 && physH >= 50;
        const double ppi = hasPhys
            ? qMin(double(width) / (double(physW) / 25.4),
                   double(height) / (double(physH) / 25.4))
            : 0.0;
        const double fallback = portrait
            ? qMin(double(width) / 720.0, double(height) / 960.0)
            : qMin(double(width) / 960.0, double(height) / 720.0);
        const double maxLogical = portrait
            ? qMin(double(width) / 720.0, double(height) / 960.0)
            : qMin(double(width) / 960.0, double(height) / 720.0);
        return qMax(0.55, qMin(qMin(hasPhys ? (ppi / 160.0) : fallback, maxLogical), 2.0));
    }

    void loadSafeArea(bool force = true)
    {
        const QString capsPath = QStringLiteral("/run/sailplay-display.ini");
        const QString userPath = QDir::homePath() + QStringLiteral("/.config/sailplay/display.ini");
        const QString projPath = QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini");
        auto fileMtime = [](const QString &p) -> qint64 {
            struct stat st;
            if (::stat(p.toLocal8Bit().constData(), &st) != 0) return -1;
            return static_cast<qint64>(st.st_mtime) * 1000000000LL + static_cast<qint64>(st.st_mtim.tv_nsec);
        };
        const qint64 mCaps = fileMtime(capsPath);
        const qint64 mUser = fileMtime(userPath);
        const qint64 mProj = fileMtime(projPath);
        if (!force && mCaps == m_capsMtime && mUser == m_userMtime && mProj == m_projMtime)
            return;
        m_capsMtime = mCaps;
        m_userMtime = mUser;
        m_projMtime = mProj;

        QSettings caps(capsPath, QSettings::IniFormat);
        QSettings user(userPath, QSettings::IniFormat);
        QSettings proj(projPath, QSettings::IniFormat);
        caps.sync();
        proj.sync();
        const int nativeW = caps.value(QStringLiteral("Display/width"), 0).toInt();
        const int nativeH = caps.value(QStringLiteral("Display/height"), 0).toInt();
        const int physW = qMax(0, caps.value(QStringLiteral("Display/widthPhysical"), 0).toInt());
        const int physH = qMax(0, caps.value(QStringLiteral("Display/heightPhysical"), 0).toInt());
        auto pick = [&](const QString &key) {
            if (user.contains(key)) return qMax(0, user.value(key, 0).toInt());
            return qMax(0, caps.value(key, 0).toInt());
        };
        const double sx = nativeW > 0 ? double(m_width) / double(nativeW) : 1.0;
        const double sy = nativeH > 0 ? double(m_height) / double(nativeH) : 1.0;
        m_uiScale = computeUiScale(m_width, m_height, physW, physH);
        kDockW = qRound(140.0 * m_uiScale);
        const int kBottomDockH = qRound(112.0 * m_uiScale);
        const bool bottomDock = m_height > m_width;
        const QString drivingSide = proj.value(QStringLiteral("Projection/drivingSide"), QStringLiteral("left")).toString();
        const bool rightDock = !bottomDock && drivingSide == QLatin1String("right");
        const double splitRatio = qBound(0.35, proj.value(QStringLiteral("Projection/dashboardSplitRatio"), 0.65).toDouble(), 0.78);
        const bool mapOnRight = proj.value(QStringLiteral("Projection/dashboardMapOnRight"), false).toBool();
        const int left = qRound(pick(QStringLiteral("Display/safeLeft")) * sx);
        const int top = qRound(pick(QStringLiteral("Display/safeTop")) * sy);
        const int right = qRound(pick(QStringLiteral("Display/safeRight")) * sx);
        const int bottom = qRound(pick(QStringLiteral("Display/safeBottom")) * sy);
        if (m_width - left - right >= qRound(320 * m_uiScale) && m_height - top - bottom >= qRound(240 * m_uiScale)) {
            m_safeLeft = left;
            m_safeTop = top;
            m_safeRight = right;
            m_safeBottom = bottom;
        } else {
            m_safeLeft = m_safeTop = m_safeRight = m_safeBottom = 0;
        }
        const int safeW = m_width - m_safeLeft - m_safeRight;
        const int safeH = m_height - m_safeTop - m_safeBottom;
        m_contentW = bottomDock ? safeW : qMax(180, safeW - kDockW);
        m_contentH = bottomDock ? qMax(180, safeH - kBottomDockH) : safeH;
        const QPointF position((!bottomDock && !rightDock) ? (m_safeLeft + kDockW) : m_safeLeft, m_safeTop);
        const bool splitChanged = qAbs(m_dashboardSplitRatio - splitRatio) > 0.0005
            || m_dashboardMapOnRight != mapOnRight;
        m_dashboardSplitRatio = splitRatio;
        m_dashboardMapOnRight = mapOnRight;
        if (m_contentRoot->position() == position
                && m_contentRoot->width() == m_contentW && m_contentRoot->height() == m_contentH
                && !splitChanged) return;
        m_contentRoot->setPosition(position);
        m_contentRoot->setSize(QSizeF(m_contentW, m_contentH));
        layoutDashboard();
        fprintf(stderr, "imira-comp: safe area insets L=%d T=%d R=%d B=%d content=%dx%d pos=%.0f,%.0f split=%.2f right=%d\n",
                m_safeLeft, m_safeTop, m_safeRight, m_safeBottom, m_contentW, m_contentH,
                position.x(), position.y(), m_dashboardSplitRatio, m_dashboardMapOnRight ? 1 : 0);
    }

    void surfaceCreated(QWaylandSurface *surface) override
    {
        fprintf(stderr, "imira-comp: surface created (%s)\n",
                qPrintable(surface->className()));
        QObject::connect(surface, &QWaylandSurface::mapped, &m_surfaceCallbacks, [this, surface]() {
            // Cover windows are the little home-screen cards — they belong
            // to the phone's launcher, not onto the TV desktop.
            const QString title = surface->title();
            bool renderer = false;
            const QString appKey = clientAppKey(surface, &renderer);
            const QString category = surface->windowProperties()
                                         .value(QStringLiteral("CATEGORY"))
                                         .toString();
            if (title.contains(QLatin1String("CoverWindow"))
                    || category == QLatin1String("cover")) {
                fprintf(stderr, "imira-comp: ignoring cover surface (%s)\n",
                        qPrintable(title));
                return;
            }
            QWaylandQuickSurface *qs =
                static_cast<QWaylandQuickSurface *>(surface);
            QWaylandSurfaceItem *item =
                static_cast<QWaylandSurfaceItem *>(createView(qs));
            item->setTouchEventsEnabled(false);
            if (title.contains(QLatin1String("Sailife UI"))) {
                // The CarLife shell (our launcher): fullscreen, no chrome,
                // no dock — it owns the whole 1920x720 screen.
                item->setParentItem(m_window->contentItem());
                item->setPosition(QPointF(0, 0));
                item->setSize(QSizeF(m_width, m_height));
                item->setZ(0);
                surface->requestSize(QSize(m_width, m_height));
                if (m_dock)
                    m_dock->setVisible(false);
                m_shellItem = item;
                defaultInputDevice()->setKeyboardFocus(surface);
                QObject::connect(surface, &QWaylandSurface::unmapped,
                                 &m_surfaceCallbacks,
                                 [this]() { m_shellItem = nullptr; });
                QObject::connect(surface, &QWaylandSurface::surfaceDestroyed,
                                 &m_surfaceCallbacks,
                                 [this]() { m_shellItem = nullptr; });
                fprintf(stderr, "imira-comp: car-UI shell fullscreen %dx%d\n",
                        m_width, m_height);
                return;
            }
            if (appKey == QLatin1String("sailplay-input-method")) {
                // Input-method windows are transparent overlays. They must
                // never enter the content stack or hide the application.
                for (int i = m_inputPanels.size() - 1; i >= 0; --i) {
                    const QPointer<QWaylandSurfaceItem> existing = m_inputPanels.at(i);
                    if (!existing || existing->surface() == surface) {
                        m_inputPanels.removeAt(i);
                        if (existing) {
                            existing->setVisible(false);
                            existing->setParentItem(nullptr);
                            existing->deleteLater();
                        }
                    }
                }
                item->setParentItem(m_window->contentItem());
                item->setZ(100000);
                m_inputPanels.append(item);
                QPointer<QWaylandSurfaceItem> panel(item);
                QPointer<QWaylandSurface> safeSurface(surface);
                auto fit = [this, panel]() {
                    if (!panel || !panel->surface()) return;
                    QWaylandSurfaceItem *item = panel.data();
                    const QSize size = item->surface()->size();
                    if (size.isEmpty()) return;
                    item->setSize(QSizeF(size));
                    const qreal base = qMin(qreal(m_width)/size.width(), qreal(m_height)/size.height());
                    const QVariant region = item->surface()->windowProperties().value(QStringLiteral("MOUSE_REGION"));
                    const int keysHeight = region.canConvert<QRegion>()
                        ? region.value<QRegion>().boundingRect().height() : 0;
                    const qreal scale = base * keyboardShrink(keysHeight * base);
                    // Scale around the top-left corner: QQuickItem scales around its centre
                    // by default, which would push the shrunk keyboard off the bottom edge.
                    item->setTransformOrigin(QQuickItem::TopLeft);
                    item->setScale(scale);
                    // Bottom-centred: the keys sit at the bottom of Maliit's full-screen
                    // surface, so they stay on the car display's bottom edge.
                    item->setPosition(QPointF((m_width-size.width()*scale)/2,
                                             m_height-size.height()*scale));
                    if (keysHeight > 0)
                        // QString::number is locale-independent (printf's %f writes "0,766"
                        // under a German locale), so tests can parse the line.
                        fprintf(stderr, "imira-comp: input-method keys %d of %d px high (scale %s)\n",
                                qRound(keysHeight * scale), m_height,
                                qPrintable(QString::number(scale, 'f', 3)));
                };
                fit();
                auto updateRegion = [safeSurface, panel, fit]() {
                    if (!safeSurface || !panel) return;
                    const QVariant value = safeSurface->windowProperties().value(QStringLiteral("MOUSE_REGION"));
                    if (value.canConvert<QRegion>()) {
                        const bool shown = !value.value<QRegion>().isEmpty();
                        if (shown) fit();
                        panel->setVisible(shown);
                    }
                };
                updateRegion();
                QObject::connect(surface, &QWaylandSurface::windowPropertyChanged, item,
                    [updateRegion](const QString &name, const QVariant &) {
                        if (name == QLatin1String("MOUSE_REGION")) updateRegion();
                    });
                QObject::connect(surface, &QWaylandSurface::sizeChanged, item, fit);
                auto remove = [this, panel]() {
                    if (!panel) return;
                    QWaylandSurfaceItem *item = panel.data();
                    m_inputPanels.removeAll(item);
                    item->setVisible(false);
                    item->setParentItem(nullptr);
                    item->deleteLater();
                };
                QObject::connect(surface, &QWaylandSurface::unmapped, item, remove);
                QObject::connect(surface, &QWaylandSurface::surfaceDestroyed, item, remove);
                fprintf(stderr, "imira-comp: private input-method overlay mapped\n");
                return;
            }
            // CarLife content window (a launched app): fills the area right
            // of the shell's dock, no chrome. CarPlay-style, an app replaces
            // the one on screen. Native apps honour the resize request and
            // render to their real viewport. Non-resizing buffers are fitted
            // without overscan or cropping so controls remain visible.
            QQuickItem *viewport = new QQuickItem(m_contentRoot);
            viewport->setSize(QSizeF(m_contentRoot->width(), m_contentRoot->height()));
            viewport->setClip(true);
            item->setParentItem(viewport);
            AppBackdrop *backdrop = new AppBackdrop(viewport);
            backdrop->setZ(-1);
            backdrop->setSize(QSizeF(viewport->width(), viewport->height()));
            auto fitBackdrop = [backdrop, viewport]() { backdrop->setSize(QSizeF(viewport->width(), viewport->height())); };
            QObject::connect(viewport, &QQuickItem::widthChanged, backdrop, fitBackdrop);
            QObject::connect(viewport, &QQuickItem::heightChanged, backdrop, fitBackdrop);
            QPointer<QQuickItem> safeBackdrop(backdrop);
            QPointer<QWaylandSurfaceItem> safeItem(item);
            QPointer<QWaylandSurface> safeSurface(surface);
            auto syncBackdropVisible = [safeBackdrop, safeItem, safeSurface]() {
                if (!safeBackdrop || !safeItem)
                    return;
                const QString t = safeSurface ? safeSurface->title() : QString();
                const bool transparentShellApp = t == QLatin1String("Sailplay Phone")
                    || t == QLatin1String("Sailplay Messages");
                safeBackdrop->setVisible(safeItem->isVisible() && !transparentShellApp);
            };
            syncBackdropVisible();
            // Hidden apps keep their viewport; never cover the car shell.
            QObject::connect(item, &QQuickItem::visibleChanged, backdrop, syncBackdropVisible);
            QObject::connect(surface, &QWaylandSurface::titleChanged, backdrop, syncBackdropVisible);
            item->setZ(m_nextContentZ++);
            item->setOpacity(0);
            surface->setProperty("sailplayViewportReady", false);
            surface->setProperty("sailplayRequestedSize", QSize());
            syncContent(item);
            QPointer<QWaylandSurfaceItem> watchedItem(item);
            QObject::connect(surface, &QWaylandSurface::sizeChanged,
                             &m_surfaceCallbacks,
                             [this, watchedItem]() {
                if (!watchedItem || !watchedItem->surface()) return;
                QWaylandSurfaceItem *item = watchedItem.data();
                QWaylandSurface *surface = item->surface();
                const QSize full(m_contentW, m_contentH);
                if (surface->property("sailplayMapBootstrap").toBool()
                        && surface->size() == full) {
                    // Acknowledge the initialized full-content buffer before
                    // the first split resize. Native map engines can otherwise
                    // retain a portrait-sized GL target behind a wide QML page.
                    surface->setProperty("sailplayMapBootstrap", false);
                    QQuickItem *viewport = item->parentItem();
                    requestViewport(surface, QSize(qRound(viewport->width()), qRound(viewport->height())));
                }
                syncContent(item);
            });
            for (int i = 0; i < m_content.count(); ++i) {
                if (!m_dashboard && m_content.at(i).visible) {
                    m_content[i].visible = false;
                    m_content[i].item->setVisible(false);
                }
            }
            for (int i = m_content.count() - 1; i >= 0; --i) {
                if (!m_content.at(i).visible
                    && ((!appKey.isEmpty() && m_content.at(i).appKey == appKey)
                        || (appKey.isEmpty() && m_content.at(i).title == title)))
                {
                    QQuickItem *viewport = m_content[i].item->parentItem();
                    m_content[i].item->setVisible(false);
                    if (viewport) {
                        viewport->setVisible(false);
                        viewport->setParentItem(nullptr);
                        viewport->deleteLater();
                    }
                    m_content.removeAt(i);
                }
            }
            m_content.append(ContentWin{item, title, appKey, renderer, true, 0});
            if (m_dashboard) layoutDashboard();
            else defaultInputDevice()->setKeyboardFocus(surface);
            // Never change a client's output while it is constructing its
            // first scene/GL engine. The first mapped buffer establishes the
            // shell role and initial render target; configure the viewport
            // after that transaction has settled.
            QPointer<QWaylandSurfaceItem> pendingItem(item);
            QPointer<QWaylandSurface> pendingSurface(surface);
            QTimer::singleShot(120, &m_surfaceCallbacks, [this, pendingItem, pendingSurface]() {
                if (!pendingItem || !pendingSurface) return;
                for (const ContentWin &c : m_content) {
                    if (c.item != pendingItem.data()) continue;
                    pendingSurface->setProperty("sailplayViewportReady", true);
                    const bool bootstrap = m_dashboard && !m_dashboardMap.isEmpty()
                        && c.appKey == m_dashboardMap
                        && pendingSurface->size() != QSize(m_contentW, m_contentH);
                    pendingSurface->setProperty("sailplayMapBootstrap", bootstrap);
                    const QQuickItem *viewport = pendingItem->parentItem();
                    requestViewport(pendingSurface.data(), bootstrap
                        ? QSize(m_contentW, m_contentH)
                        : QSize(qRound(viewport->width()), qRound(viewport->height())));
                    syncContent(pendingItem.data());
                    break;
                }
            });
            // Apps which intentionally ignore configure still get a fitted
            // view. Native resize-aware clients become visible on sizeChanged.
            QTimer::singleShot(1000, m_window, [pendingItem]() {
                if (pendingItem) pendingItem->setOpacity(1);
            });
            QObject::connect(surface, &QWaylandSurface::unmapped, &m_surfaceCallbacks,
                             [this, pendingItem]() { if (pendingItem) removeContent(pendingItem.data()); });
            QObject::connect(surface, &QWaylandSurface::surfaceDestroyed, &m_surfaceCallbacks,
                             [this, pendingItem]() { if (pendingItem) removeContent(pendingItem.data()); });
            // Belt and braces: whatever path tears the surface object down,
            // the entry must never outlive it.
            QObject::connect(surface, &QObject::destroyed, &m_surfaceCallbacks,
                             [this, pendingItem](QObject *) { if (pendingItem) removeContent(pendingItem.data()); });
            fprintf(stderr,
                    "imira-comp: carlife content '%s' %dx%d at x=%d y=%d\n",
                    qPrintable(title), m_contentW, m_contentH, m_safeLeft + kDockW, m_safeTop);
        });
        // Content viewport negotiation is deferred until after mapping.
        // The shell configures its own global size in the mapped branch.
    }

    // Topmost window under the cursor (stacking order = list order).
    WindowChrome *chromeAt(const QPointF &pos) const
    {
        for (int i = m_chromes.count() - 1; i >= 0; --i) {
            WindowChrome *c = m_chromes.at(i);
            if (c->minimized)
                continue;
            const QRectF r(c->position(), QSizeF(c->width(), c->height()));
            if (r.contains(pos))
                return c;
        }
        return nullptr;
    }

    // --- CarLife shell/content management --------------------------------
    // The shell ('CarLife UI') is fullscreen; launched apps are chromeless
    // content windows to the right of carui's own dock (kDockW). Hit-test
    // and command handling live here; see pointerEvent() and pollCarlifeCmd().
    struct ContentWin {
        QPointer<QWaylandSurfaceItem> item;
        QString title;
        QString appKey;
        bool renderer;
        bool visible;
        quint64 hiddenOrder;
    };

    static QString clientAppKey(QWaylandSurface *surface, bool *renderer = nullptr)
    {
        if (renderer) *renderer = false;
        if (!surface || !surface->client())
            return QString();
        const qint64 pid = surface->client()->processId();
        QString key;
        QFile f(QStringLiteral("/proc/%1/environ").arg(pid));
        const QByteArray prefix("CARLIFE_APP_KEY=");
        const QList<QByteArray> vars = f.open(QIODevice::ReadOnly) ? f.readAll().split(char(0)) : QList<QByteArray>();
        for (const QByteArray &v : vars) {
            if (v.startsWith(prefix)) {
                key = QString::fromLatin1(v.mid(prefix.size()));
                break;
            }
        }
        QFile record(QStringLiteral("/run/user/100000/sailplay-app-%1").arg(pid));
        QFile stat(QStringLiteral("/proc/%1/stat").arg(pid));
        if (record.open(QIODevice::ReadOnly) && stat.open(QIODevice::ReadOnly)) {
            const QList<QByteArray> identity = record.readAll().split('\n');
            const QByteArray data = stat.readAll();
            const QList<QByteArray> fields = data.mid(data.lastIndexOf(')') + 2).simplified().split(' ');
            if (identity.size() >= 2 && fields.size() > 19 && identity[1] == fields[19]
                    && (key.isEmpty() || key == QString::fromLatin1(identity[0]))) {
                if (renderer) *renderer = identity.value(2) == "renderer";
                return QString::fromLatin1(identity[0]);
            }
        }
        return key;
    }

    QWaylandSurfaceItem *contentItemAt(const QPointF &pos) const
    {
        for (int i = m_inputPanels.size()-1; i >= 0; --i) {
            const QPointer<QWaylandSurfaceItem> panel = m_inputPanels.at(i);
            if (!panel || !panel->isVisible() || !panel->surface()) continue;
            const QPointF local = panel->mapFromScene(pos);
            const QVariant mouseRegion = panel->surface()->windowProperties().value(QStringLiteral("MOUSE_REGION"));
            const bool accepts = mouseRegion.canConvert<QRegion>()
                ? mouseRegion.value<QRegion>().contains(local.toPoint())
                : panel->surface()->inputRegionContains(local.toPoint());
            if (panel->contains(local) && accepts)
                return panel.data();
        }
        for (int i = m_content.count() - 1; i >= 0; --i) {
            const ContentWin &c = m_content.at(i);
            if (!c.visible)
                continue;
            // The shell opens legacy previews. SDK renderers handle their
            // dashboard gestures through the same Wayland input as fullscreen.
            if (m_dashboard && m_shellItem && !c.renderer)
                continue;
            if (c.item->parentItem()->contains(c.item->parentItem()->mapFromScene(pos))
                    && c.item->contains(c.item->mapFromScene(pos)))
                return c.item;
        }
        if (m_shellItem
            && m_shellItem->contains(m_shellItem->mapFromScene(pos)))
            return m_shellItem;
        return nullptr;
    }

    bool isInputPanel(QWaylandSurfaceItem *item) const { return m_inputPanels.contains(item); }

    // Jolla's keyboard sizes its keys from the display's short side, as on a phone in
    // landscape, so on a wide car display its keys take about 60 % of the height and
    // hide the search field. Shrink the overlay uniformly so the keys use at most
    // Keyboard/heightPercent of the display height (display.ini, 25-80, default 40;
    // read each time the keyboard opens, so a change needs no restart).
    qreal keyboardShrink(qreal keysHeight) const
    {
        if (keysHeight <= 0 || m_height <= 0) return 1.0;
        QSettings user(QDir::homePath() + QStringLiteral("/.config/sailplay/display.ini"), QSettings::IniFormat);
        bool ok = false;
        int percent = user.value(QStringLiteral("Keyboard/heightPercent"), 40).toInt(&ok);
        if (!ok) percent = 40;
        percent = qBound(25, percent, 80);
        const qreal target = m_height * percent / 100.0;
        return keysHeight > target ? target / keysHeight : 1.0;
    }

    void removeContent(QWaylandSurfaceItem *item)
    {
        for (int i = m_content.count() - 1; i >= 0; --i) {
            if (m_content.at(i).item == item) {
                // A closed/unmapped client's view can retain a black buffer.
                // Removing only its bookkeeping entry leaves that view above
                // the restored map, even though it can no longer receive input.
                QQuickItem *viewport = item->parentItem();
                item->setVisible(false);
                if (viewport) {
                    viewport->setVisible(false);
                    viewport->setParentItem(nullptr);
                    viewport->deleteLater();
                }
                m_content.removeAt(i);
            }
        }
    }

    // Fit a content surface into the area right of the dock, aspect
    // preserving, never cropped (same approach as WindowChrome::syncToSurface):
    // the item is
    // sized to the raw buffer and SCALED — clients that honour the 1780x720
    // request land at scale 1, the rest get fitted anyway.
    // Keep the compositor framebuffer full-sized, but expose the actual app
    // viewport as that client's screen. Screen.width/height layouts otherwise
    // continue to use the global 1920x720 mode despite a shell configure.
    void requestViewport(QWaylandSurface *surface, const QSize &size)
    {
        if (!surface->property("sailplayViewportReady").toBool()) return;
        if (surface->property("sailplayMapBootstrap").toBool()
                && size != QSize(m_contentW, m_contentH)) return;
        if (!surface) return;
        QWaylandClient *client = surface->client();
        if (!client || !client->client()) return;
        if (client->property("sailplayViewportSize").toSize() != size) {
            struct Update { QWaylandOutput *output; QSize size; int sent; } update{primaryOutput(), size, 0};
            wl_client_for_each_resource(client->client(), [](wl_resource *resource, void *opaque) -> wl_iterator_result {
                Update *u = static_cast<Update *>(opaque);
                if (strcmp(wl_resource_get_class(resource), "wl_output") != 0
                        || QWaylandOutput::fromResource(resource) != u->output)
                    return WL_ITERATOR_CONTINUE;
                const QSize original = u->output->geometry().size();
                const QSize physical = u->output->physicalSize();
                const int pw = original.width() ? qRound(physical.width() * qreal(u->size.width()) / original.width()) : 0;
                const int ph = original.height() ? qRound(physical.height() * qreal(u->size.height()) / original.height()) : 0;
                wl_output_send_geometry(resource, 0, 0, pw, ph, int(u->output->subpixel()),
                    u->output->manufacturer().toUtf8().constData(), u->output->model().toUtf8().constData(), int(u->output->transform()));
                wl_output_send_mode(resource, WL_OUTPUT_MODE_CURRENT | WL_OUTPUT_MODE_PREFERRED,
                    u->size.width(), u->size.height(), u->output->mode().refreshRate);
                if (wl_resource_get_version(resource) >= WL_OUTPUT_DONE_SINCE_VERSION)
                    wl_output_send_done(resource);
                ++u->sent;
                return WL_ITERATOR_CONTINUE;
            }, &update);
            if (update.sent) client->setProperty("sailplayViewportSize", size);
            fprintf(stderr, "imira-comp: client viewport pid=%lld screen=%dx%d outputs=%d\n",
                (long long)client->processId(), size.width(), size.height(), update.sent);
        }
        // Repeated dashboard refreshes must not reconfigure an unchanged
        // surface. Keep a retry when an early configure was not honoured.
        if (surface->property("sailplayRequestedSize").toSize() != size
                || surface->size() != size) {
            surface->setProperty("sailplayRequestedSize", size);
            surface->requestSize(size);
        }
        wl_client_flush(client->client());
    }

    void syncContent(QWaylandSurfaceItem *item)
    {
        if (!item || !item->surface() || !item->parentItem())
            return;
        const QSize s = item->surface()->size();
        const QSize requested = item->surface()->property("sailplayRequestedSize").toSize();
        if (!item->surface()->property("sailplayMapBootstrap").toBool()
                && !requested.isEmpty() && s == requested) item->setOpacity(1);
        if (s.isEmpty())
            return;
        item->setSize(QSizeF(s));
        item->setTransformOrigin(QQuickItem::Center);
        const qreal aw = item->parentItem()->width();
        const qreal ah = item->parentItem()->height();
        const qreal scale = qMin(aw / s.width(), ah / s.height());
        item->setScale(scale);
        item->setPosition(QPointF((aw - s.width()) / 2.0,
                                  (ah - s.height()) / 2.0));
        fprintf(stderr,
                "imira-comp: content fit '%s' surface=%dx%d scale=%.2f\n",
                qPrintable(item->surface()->title()), s.width(), s.height(),
                scale);
    }

    void layoutDashboard()
    {
        const qreal aw = m_contentW;
        const qreal ah = m_contentH;
        const qreal scale = m_uiScale;
        const qreal gap = 16 * scale;
        const qreal top = 16.0 * ah / 720.0;
        const qreal mapWidth = (aw - 3 * gap) * m_dashboardSplitRatio;
        const qreal musicWidth = aw - mapWidth - 3 * gap;
        for (ContentWin &c : m_content) {
            if (!c.item || !c.item->surface() || !c.item->parentItem()) continue;
            if (!m_dashboard && !c.visible) continue;
            const bool map = !m_dashboardMap.isEmpty() && c.appKey == m_dashboardMap;
            const bool music = !m_dashboardMusic.isEmpty() && c.appKey == m_dashboardMusic;
            if (m_dashboard && !map && !music) {
                c.visible = false;
                c.item->setVisible(false);
                continue; // Hidden apps must not be resized to the music card.
            }
            QQuickItem *viewport = c.item->parentItem();
            const qreal mapX = m_dashboardMapOnRight ? (musicWidth + 2 * gap) : 0;
            const qreal musicX = m_dashboardMapOnRight ? gap : (mapWidth + 2 * gap);
            viewport->setPosition(m_dashboard
                ? QPointF(map ? mapX : musicX, top) : QPointF(0, 0));
            viewport->setSize(m_dashboard
                ? QSizeF(map ? mapWidth + 16 * scale : musicWidth, ah - 2 * top)
                : QSizeF(aw, ah));
            if (m_dashboard) {
                c.visible = map || music;
                viewport->setVisible(c.visible);
                c.item->setVisible(c.visible);
            }
            QWaylandSurface *surface = c.item->surface();
            const QSize requested = surface->property("sailplayMapBootstrap").toBool()
                ? QSize(m_contentW, m_contentH)
                : QSize(qRound(viewport->width()), qRound(viewport->height()));
            requestViewport(surface, requested);
            syncContent(c.item);
        }
    }

    QWaylandSurface *shellSurface() const
    {
        return m_shellItem ? m_shellItem->surface() : nullptr;
    }

    void pollCarlifeCmd()
    {
        loadSafeArea(false);
        // A sandboxed client can map before its supervisor publishes the
        // PID/start-time marker. Resolve that identity before app switching.
        bool identityChanged = false;
        for (ContentWin &content : m_content) {
            if (!content.item || !content.item->surface()) continue;
            if (!content.appKey.isEmpty() && content.renderer) continue;
            bool renderer = false;
            const QString key = clientAppKey(content.item->surface(), &renderer);
            if (content.appKey.isEmpty() && !key.isEmpty()) {
                content.appKey = key;
                identityChanged = true;
            }
            if (renderer && key == content.appKey && !content.renderer) {
                content.renderer = true;
                identityChanged = true;
                QWaylandClient *client = content.item->surface()->client();
                fprintf(stderr, "imira-comp: renderer identity pid=%lld key='%s'\n",
                    client ? (long long)client->processId() : -1LL, qPrintable(content.appKey));
            }
        }
        if (identityChanged && m_dashboard) layoutDashboard();
        if (m_cmdFd < 0)
            openCmdFifo();
        if (m_cmdFd < 0)
            return;
        char buf[4096];
        for (;;) {
            const ssize_t n = ::read(m_cmdFd, buf, sizeof(buf));
            if (n > 0) {
                m_cmdBuf.append(buf, int(n));
                if (m_cmdBuf.size() > 65536)
                    m_cmdBuf = m_cmdBuf.right(4096);
            } else {
                break;
            }
        }
        const int lastNl = m_cmdBuf.lastIndexOf('\n');
        if (lastNl < 0)
            return;
        const QByteArray chunk = m_cmdBuf.left(lastNl);
        m_cmdBuf.remove(0, lastNl + 1);
        const QList<QByteArray> lines = chunk.split('\n');
        for (const QByteArray &line : lines) {
            const QByteArray t = line.trimmed();
            if (t.startsWith("D ")) {
                const QList<QByteArray> keys = t.mid(2).split(' ');
                if (keys.size() != 2) continue;
                m_dashboard = true;
                m_dashboardMap = keys[0] == "-" ? QString() : QString::fromLatin1(keys[0]);
                m_dashboardMusic = keys[1] == "-" ? QString() : QString::fromLatin1(keys[1]);
                layoutDashboard();
                if (m_shellItem)
                    defaultInputDevice()->setKeyboardFocus(m_shellItem->surface());
            } else if (t == "H" || t.startsWith("H ")) {
                m_dashboard = false;
                m_dashboardMap.clear(); m_dashboardMusic.clear();
                // H only hides. Resizing every hidden app here caused a
                // split -> full -> split configure burst for H followed by D.
                // The selected app is resized when S actually restores it.
                // Home/settings means no content surface may remain visible.
                // Hide all, so an earlier state bug cannot leave a second
                // window receiving input behind the first one.
                for (int i = 0; i < m_content.count(); ++i) {
                    if (m_content.at(i).visible) {
                        m_content[i].visible = false;
                        m_content[i].hiddenOrder = ++m_hideSerial;
                        m_content[i].item->setVisible(false);
                    }
                }
                if (m_shellItem)
                    defaultInputDevice()->setKeyboardFocus(m_shellItem->surface());
            } else if (t == "S" || t.startsWith("S ")) {
                // Restore exactly one hidden app. Find the target first; if
                // it no longer exists, preserve the current visible window.
                const QString want = QString::fromUtf8(t.mid(1).trimmed());
                int target = -1;
                if (want.isEmpty()) {
                    quint64 newest = 0;
                    for (int i = 0; i < m_content.count(); ++i) {
                        if (!m_content.at(i).visible
                            && m_content.at(i).hiddenOrder >= newest) {
                            newest = m_content.at(i).hiddenOrder;
                            target = i;
                        }
                    }
                } else {
                    for (int i = m_content.count() - 1; i >= 0; --i) {
                        if (!m_content.at(i).visible
                            && m_content.at(i).appKey == want) {
                            target = i;
                            break;
                        }
                    }
                }
                // Backward compatibility for surfaces launched before app keys were
                // introduced; new launches always use the stable key.
                if (target < 0 && !want.isEmpty()) {
                    for (int i = m_content.count() - 1; i >= 0; --i) {
                        if (!m_content.at(i).visible
                            && m_content.at(i).title.contains(want)) {
                            target = i;
                            break;
                        }
                    }
                }
                if (target >= 0) {
                    fprintf(stderr,
                            "imira-comp: restore want='%s' title='%s' key='%s'\n",
                            qPrintable(want), qPrintable(m_content.at(target).title),
                            qPrintable(m_content.at(target).appKey));
                    for (int i = 0; i < m_content.count(); ++i) {
                        if (i != target && m_content.at(i).visible) {
                            m_content[i].visible = false;
                            m_content[i].item->setVisible(false);
                        }
                    }
                    m_dashboard = false;
                    m_content[target].visible = true;
                    layoutDashboard();
                    m_content[target].item->parentItem()->setVisible(true);
                    m_content[target].item->setVisible(true);
                    m_content[target].item->setZ(m_nextContentZ++);
                    defaultInputDevice()->setKeyboardFocus(m_content[target].item->surface());
                } else {
                    fprintf(stderr, "imira-comp: restore miss want='%s'\n",
                            qPrintable(want));
                }
            }
        }
    }

    void setDock(DockItem *dock) { m_dock = dock; }

    // For the phone app's monitor: which windows are on the TV right now.
    // One line per window: "pid<TAB>title<TAB>minimized".
    void writeStatus() const
    {
        QFile f(QStringLiteral("/tmp/imira-tv-status.tmp"));
        if (!f.open(QIODevice::WriteOnly | QIODevice::Truncate))
            return;
        for (WindowChrome *c : m_chromes) {
            QWaylandSurface *surface = c->surfaceItem()->surface();
            f.write(QByteArray::number(
                        (qlonglong)surface->client()->processId()));
            f.write("\t");
            f.write(surface->title().toUtf8());
            f.write("\t");
            f.write(c->minimized ? "1" : "0");
            f.write("\n");
        }
        f.close();
        rename("/tmp/imira-tv-status.tmp", "/tmp/imira-tv-status");
    }

    void raise(WindowChrome *chrome)
    {
        m_chromes.removeAll(chrome);
        m_chromes.append(chrome);
        chrome->setZ(++m_zCounter);
        defaultInputDevice()->setKeyboardFocus(
            chrome->surfaceItem()->surface());
    }

    // Keep every window graspable: oversized clients are asked to shrink
    // to the workspace, and positions are clamped so title bar and resize
    // grip stay on screen.
    void clampChrome(WindowChrome *chrome)
    {
        const qreal wsW = m_width;
        const qreal wsH = m_height - DockItem::kHeight;
        if (chrome->width() > wsW || chrome->height() > wsH) {
            // Fix the frame to the workspace right away — a client that
            // ignores the shrink request gets scaled into it instead of
            // hanging over the screen edge.
            chrome->userSize = QSizeF(qMin(chrome->width(), wsW),
                                      qMin(chrome->height(), wsH));
            if (!chrome->zoomMode)
                chrome->surfaceItem()->surface()->requestSize(
                    QSize((int)qMin(chrome->width(), wsW),
                          (int)qMin(chrome->height(), wsH)
                              - WindowChrome::kTitle));
            chrome->syncToSurface();
        }
        QPointF p = chrome->position();
        p.setX(qBound(0.0, p.x(), qMax(0.0, wsW - chrome->width())));
        p.setY(qBound(0.0, p.y(), qMax(0.0, wsH - chrome->height())));
        chrome->setPosition(p);
    }

    void minimizeWindow(WindowChrome *chrome)
    {
        chrome->minimized = true;
        chrome->setVisible(false);
        if (m_dock)
            m_dock->update();
    }

    void restoreWindow(WindowChrome *chrome)
    {
        chrome->minimized = false;
        chrome->setVisible(true);
        raise(chrome);
        if (m_dock)
            m_dock->update();
    }

    // The window whose client binary matches the given comm name (15-byte
    // kernel-truncated), used by the dock's task-bar behaviour.
    WindowChrome *findByComm(const QByteArray &comm) const
    {
        for (WindowChrome *c : m_chromes) {
            const qint64 pid = c->surfaceItem()->surface()->client()
                                   ->processId();
            QFile f(QStringLiteral("/proc/%1/comm").arg(pid));
            if (f.open(QIODevice::ReadOnly)
                    && f.readAll().trimmed() == comm)
                return c;
        }
        return nullptr;
    }

    void toggleMaximize(WindowChrome *chrome)
    {
        QWaylandSurface *surface = chrome->surfaceItem()->surface();
        if (!chrome->maximized) {
            chrome->restoreGeometry =
                QRectF(chrome->position(),
                       QSizeF(chrome->width(), chrome->height()));
            chrome->setPosition(QPointF(0, 0));
            chrome->userSize =
                QSizeF(m_width, m_height - DockItem::kHeight);
            if (!chrome->zoomMode)
                surface->requestSize(QSize(
                    m_width,
                    m_height - DockItem::kHeight - WindowChrome::kTitle));
            chrome->maximized = true;
        } else {
            chrome->setPosition(chrome->restoreGeometry.topLeft());
            chrome->userSize = chrome->restoreGeometry.size();
            if (!chrome->zoomMode)
                surface->requestSize(QSize(
                    (int)chrome->restoreGeometry.width(),
                    (int)chrome->restoreGeometry.height()
                        - WindowChrome::kTitle));
            chrome->maximized = false;
        }
        chrome->syncToSurface();
    }

    void closeWindow(WindowChrome *chrome)
    {
        // wl_shell has no polite close request; SIGTERM is what the apps
        // handle cleanly anyway. If the client process is already gone
        // (zombie frame: the terminal died but its window stayed), there
        // is nobody left to exit for us — remove the chrome ourselves.
        const qint64 pid =
            chrome->surfaceItem()->surface()->client()->processId();
        if (!QFile::exists(QStringLiteral("/proc/%1").arg(pid))) {
            fprintf(stderr, "imira-comp: close on dead client %lld\n",
                    (long long)pid);
            removeChrome(chrome);
            return;
        }
        chrome->surfaceItem()->surface()->client()->kill(SIGTERM);
    }

    void removeChrome(WindowChrome *chrome)
    {
        if (!m_chromes.removeAll(chrome))
            return;
        fprintf(stderr, "imira-comp: window gone (%d left)\n",
                m_chromes.count());
        // Out of the scene NOW — the deferred delete alone left a ghost
        // frame on screen when a client died behind our back.
        chrome->setVisible(false);
        chrome->setParentItem(nullptr);
        chrome->deleteLater();
        if (!m_chromes.isEmpty())
            raise(m_chromes.last());
        if (m_dock)
            m_dock->update();
    }

private:

    QQuickWindow *m_window;
    int m_width;
    int m_height;
    int m_zCounter = 0;
    QVector<WindowChrome *> m_chromes;
    DockItem *m_dock = nullptr;

    // CarLife shell/content state (see contentItemAt / pollCarlifeCmd)
    int kDockW = 140;   // scaled to the selected projection resolution
    double m_uiScale = 1.0;
    int m_safeLeft = 0, m_safeTop = 0, m_safeRight = 0, m_safeBottom = 0;
    int m_contentW = 0, m_contentH = 0;
    double m_dashboardSplitRatio = 0.65;
    bool m_dashboardMapOnRight = false;
    qint64 m_capsMtime = -2, m_userMtime = -2, m_projMtime = -2;
    QPointer<QWaylandSurfaceItem> m_shellItem;
    QQuickItem *m_contentRoot = nullptr;
    QVector<ContentWin> m_content;
    QList<QPointer<QWaylandSurfaceItem> > m_inputPanels;
    bool m_dashboard = false;
    QString m_dashboardMap, m_dashboardMusic;
    int m_nextContentZ = 10;
    quint64 m_hideSerial = 0;
    static QByteArray cmdPath()
    {
        QByteArray runtime = qgetenv("XDG_RUNTIME_DIR");
        if (runtime.isEmpty())
            runtime = QByteArray("/run/user/") + QByteArray::number(static_cast<qulonglong>(::geteuid()));
        return runtime + "/imira-touch";
    }

    void openCmdFifo()
    {
        const QByteArray path = cmdPath();
        struct stat st;
        if (::lstat(path.constData(), &st) == 0) {
            if (!S_ISFIFO(st.st_mode) || st.st_uid != ::geteuid())
                return;
            ::unlink(path.constData());
        }
        if (::mkfifo(path.constData(), 0600) < 0)
            return;
        ::chmod(path.constData(), 0600);
        m_cmdFd = ::open(path.constData(), O_RDONLY | O_NONBLOCK | O_NOFOLLOW);
        if (m_cmdFd >= 0)
            m_cmdWriterFd = ::open(path.constData(), O_WRONLY | O_NONBLOCK | O_NOFOLLOW);
    }

    int m_cmdFd = -1;
    int m_cmdWriterFd = -1;
    QByteArray m_cmdBuf;
    // Disconnect callbacks before derived members and base-owned surfaces die.
    QObject m_surfaceCallbacks;
};

// Task-bar half of the dock (needs the full Compositor type).
bool DockItem::isRunning(const App &app) const
{
    if (!m_comp)
        return false;
    const QByteArray comm =
        app.exec.section(QLatin1Char('/'), -1).left(15).toUtf8();
    return m_comp->findByComm(comm) != nullptr;
}

bool DockItem::activateExisting(const App &app)
{
    if (!m_comp)
        return false;
    const QByteArray comm =
        app.exec.section(QLatin1Char('/'), -1).left(15).toUtf8();
    WindowChrome *chrome = m_comp->findByComm(comm);
    if (!chrome)
        return false;
    m_comp->restoreWindow(chrome);
    return true;
}

// Steals the external keyboard/pointer from lipstick (EVIOCGRAB) and feeds
// them into the compositor: the cursor lives on the TV, the phone's own
// touchscreen and buttons are untouched (they never match the capability
// checks below).
class InputManager : public QObject
{
public:
    InputManager(Compositor *comp, CursorItem *cursor, DockItem *dock,
                 int width, int height,
                 const std::function<void()> &screenshot)
        : m_comp(comp), m_cursor(cursor), m_dock(dock),
          m_screenshot(screenshot), m_w(width), m_h(height),
          m_pos(width / 2, height / 2)
    {
        m_cursor->setPosition(m_pos);
        startPrivateInput();
        // carui drives shell<->app switching through command lines appended
        // to /tmp/imira-touch ("H" hide current app -> home, "S" show the
        // hidden one again). Poll on the main thread, where the items live.
        auto *cmd = new QTimer(this);
        connect(cmd, &QTimer::timeout, this,
                [this]() { m_comp->pollCarlifeCmd(); });
        cmd->start(120);
    }

    ~InputManager() override
    {
        if (m_privateFd>=0) { close(m_privateFd);unlink(privatePath()); }
    }

private:
    static const char *privatePath() { return "/run/user/100000/sailplay-touch.sock"; }
    void startPrivateInput()
    {
        struct stat st;
        if (lstat(privatePath(),&st)==0) {
            if (!S_ISSOCK(st.st_mode) || st.st_uid!=geteuid()) qFatal("unsafe Sailplay input socket path");
            unlink(privatePath());
        }
        m_privateFd=socket(AF_UNIX,SOCK_DGRAM|SOCK_NONBLOCK|SOCK_CLOEXEC,0);
        if (m_privateFd<0) qFatal("Sailplay input socket failed");
        sockaddr_un addr={};addr.sun_family=AF_UNIX;
        strncpy(addr.sun_path,privatePath(),sizeof(addr.sun_path)-1);
        if (bind(m_privateFd,reinterpret_cast<sockaddr *>(&addr),sizeof(addr))<0
                || chmod(privatePath(),0600)<0) qFatal("Sailplay input bind failed");
        auto *notifier=new QSocketNotifier(m_privateFd,QSocketNotifier::Read,this);
        connect(notifier,&QSocketNotifier::activated,this,[this](int) {
            char data[64];ssize_t n;
            while ((n=recv(m_privateFd,data,sizeof(data)-1,0))>0) {
                data[n]=0;int down,x,y;char extra;
                int key;
                if (sscanf(data,"K %d %d%c",&down,&key,&extra)==2) {
                    if (down<0 || down>1 || (key!=KEY_BACK && key!=KEY_UP
                            && key!=KEY_DOWN && key!=KEY_LEFT && key!=KEY_RIGHT
                            && key!=KEY_ENTER && key!=KEY_TAB && key!=KEY_SPACE
                            && key!=KEY_BACKSPACE && key!=KEY_HOMEPAGE)) continue;
                    input_event ev={};ev.type=EV_KEY;ev.code=key;ev.value=down;
                    keyEvent(ev);
                    continue;
                }
                if (sscanf(data,"T %d %d %d%c",&down,&x,&y,&extra)!=3
                        || down<0 || down>1 || x<0 || x>=m_w || y<0 || y>=m_h) continue;
                m_pos=QPointF(x,y);m_cursor->setPosition(m_pos);
                if (m_contentPressed) {
                    auto *seat=m_comp->defaultInputDevice();
                    seat->sendMouseMoveEvent(m_contentPressed,m_contentPressed->mapFromScene(m_pos),m_pos);
                }
                if (bool(down)!=m_privateDown) {
                    input_event ev={};ev.type=EV_KEY;ev.code=BTN_LEFT;ev.value=down;
                    pointerEvent(ev);m_privateDown=bool(down);
                }
            }
        });
        fprintf(stderr,"imira-comp: private Sailplay input ready (no global input grab)\n");
    }
    int m_privateFd=-1;
    bool m_privateDown=false;

    static bool hasBit(const unsigned long *bits, int bit)
    {
        return bits[bit / (8 * sizeof(long))]
               & (1ul << (bit % (8 * sizeof(long))));
    }

    void scan()
    {
        // A Bluetooth keyboard that reconnects gets NEW device nodes; the
        // old grabbed fds die silently. Drop them so the fresh nodes are
        // picked up below (the phone cursor came back as a zombie once).
        for (auto it = m_open.begin(); it != m_open.end();) {
            char probe[8];
            if (ioctl(it.value().fd, EVIOCGNAME(sizeof(probe)), probe) < 0) {
                fprintf(stderr, "imira-comp: input gone (%s)\n",
                        qPrintable(it.key()));
                // The notifier must die WITH the fd — a surviving notifier
                // would latch onto whatever new device reuses the number.
                it.value().notifier->setEnabled(false);
                it.value().notifier->deleteLater();
                close(it.value().fd);
                it = m_open.erase(it);
            } else {
                ++it;
            }
        }
        DIR *dir = opendir("/dev/input");
        if (!dir)
            return;
        while (dirent *e = readdir(dir)) {
            if (strncmp(e->d_name, "event", 5) != 0)
                continue;
            const QString path =
                QStringLiteral("/dev/input/") + QLatin1String(e->d_name);
            if (m_open.contains(path))
                continue;
            tryDevice(path);
        }
        closedir(dir);
    }

    void tryDevice(const QString &path)
    {
        int fd = open(path.toLocal8Bit().constData(),
                      O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (fd < 0)
            return;
        unsigned long keyBits[KEY_MAX / (8 * sizeof(long)) + 1] = {};
        unsigned long relBits[REL_MAX / (8 * sizeof(long)) + 1] = {};
        ioctl(fd, EVIOCGBIT(EV_KEY, sizeof(keyBits)), keyBits);
        ioctl(fd, EVIOCGBIT(EV_REL, sizeof(relBits)), relBits);
        const bool pointer = hasBit(relBits, REL_X) && hasBit(keyBits, BTN_LEFT);
        const bool keyboard =
            hasBit(keyBits, KEY_A) && hasBit(keyBits, KEY_ENTER)
            && !hasBit(relBits, REL_X);
        if (!pointer && !keyboard) {
            close(fd);
            return;             // touchscreen, phone buttons, sensors, …
        }
        char name[128] = "?";
        ioctl(fd, EVIOCGNAME(sizeof(name)), name);
        if (ioctl(fd, EVIOCGRAB, 1) < 0) {
            close(fd);
            return;
        }
        fprintf(stderr, "imira-comp: input %s: %s (%s)\n",
                pointer ? "pointer" : "keyboard", name,
                qPrintable(path));
        auto *notifier = new QSocketNotifier(fd, QSocketNotifier::Read, this);
        m_open.insert(path, { fd, notifier });
        connect(notifier, &QSocketNotifier::activated, this,
                [this, fd, pointer, path, notifier](int) {
                    if (!drain(fd, pointer)) {
                        notifier->setEnabled(false);
                        notifier->deleteLater();
                        close(fd);
                        m_open.remove(path);
                        fprintf(stderr, "imira-comp: input gone (%s)\n",
                                qPrintable(path));
                    }
                });
    }

    bool drain(int fd, bool pointer)
    {
        struct input_event ev;
        for (;;) {
            const ssize_t n = read(fd, &ev, sizeof(ev));
            if (n < 0)
                return errno == EAGAIN; // false = device disappeared
            if (n != sizeof(ev))
                return true;
            if (pointer)
                pointerEvent(ev);
            else
                keyEvent(ev);
        }
    }

    void pointerEvent(const input_event &ev)
    {
        QWaylandInputDevice *seat = m_comp->defaultInputDevice();
        if (ev.type == EV_REL && ev.code == REL_WHEEL) {
            seat->sendMouseWheelEvent(Qt::Vertical, ev.value * 15);
            return;
        } else if (ev.type == EV_REL
                   && (ev.code == REL_X || ev.code == REL_Y)) {
            if (ev.code == REL_X)
                m_pos.setX(qBound(0.0, m_pos.x() + ev.value, (double)m_w - 1));
            else
                m_pos.setY(qBound(0.0, m_pos.y() + ev.value, (double)m_h - 1));
            // A pressed content window follows the pointer (Flickable
            // scrolling in apps needs press-move-release).
            if (m_contentPressed) {
                seat->sendMouseMoveEvent(m_contentPressed,
                                         m_contentPressed->mapFromScene(m_pos),
                                         m_pos);
            }
            return;
        } else if (ev.type == EV_KEY
                   && (ev.code == BTN_LEFT || ev.code == BTN_RIGHT
                       || ev.code == BTN_MIDDLE)) {
            const Qt::MouseButton b = ev.code == BTN_LEFT ? Qt::LeftButton
                                    : ev.code == BTN_RIGHT ? Qt::RightButton
                                                           : Qt::MiddleButton;
            if (b == Qt::LeftButton && !ev.value && (m_drag || m_resize)) {
                m_drag = nullptr;   // end of a move…
                m_resize = nullptr; // …or of a resize
                return;
            }
            if (b == Qt::LeftButton && !ev.value && m_contentPressed) {
                const QPointF local = m_contentPressed->mapFromScene(m_pos);
                seat->sendMouseMoveEvent(m_contentPressed, local, m_pos);
                seat->sendMouseReleaseEvent(b, local, m_pos);
                m_contentPressed = nullptr;
                return;
            }
            // The dock swallows its clicks before any window sees them.
            if (b == Qt::LeftButton && ev.value && m_dock
                    && m_dock->isVisible()
                    && m_pos.y() >= m_dock->position().y()) {
                m_dock->handleClick(m_pos);
                return;
            }
            // CarLife shell and content windows carry no chrome; route by
            // hit-testing the registered items directly.
            QWaylandSurfaceItem *item = m_comp->contentItemAt(m_pos);
            if (!item)
                return;
            const QPointF local = item->mapFromScene(m_pos);
            seat->sendMouseMoveEvent(item, local, m_pos);
            QWaylandSurfaceView *mf = seat->mouseFocus();
            fprintf(stderr,
                    "imira: click %s at (%.0f,%.0f) on '%s' local(%.0f,%.0f)"
                    " focus=%p\n",
                    ev.value ? "DOWN" : "UP", m_pos.x(), m_pos.y(),
                    qPrintable(item->surface()->title()), local.x(),
                    local.y(), (void *)mf);
            if (ev.value) {
                if (!m_comp->isInputPanel(item))
                    seat->setKeyboardFocus(item->surface());
                QPointer<QWaylandSurface> keyboardFocus(seat->keyboardFocus());
                seat->sendMousePressEvent(b, local, m_pos);
                if (m_comp->isInputPanel(item) && keyboardFocus)
                    seat->setKeyboardFocus(keyboardFocus.data());
                if (b == Qt::LeftButton)
                    m_contentPressed = item;
            } else {
                seat->sendMouseReleaseEvent(b, local, m_pos);
            }
            return;
        } else if (ev.type == EV_SYN) {
            m_cursor->setPosition(m_pos);
            if (m_drag) {
                QPointF p = m_pos - m_dragOffset;
                p.setX(qBound(-(m_drag->width() - 120.0), p.x(),
                              (qreal)m_w - 120.0));
                p.setY(qBound(0.0, p.y(),
                              (qreal)m_h - DockItem::kHeight
                                  - WindowChrome::kTitle));
                m_drag->setPosition(p);
                return;
            }
            if (m_resize) {
                const QPointF d = m_pos - m_resizeStart;
                QRectF g = m_resizeGeo;
                if (m_resizeEdges & WindowChrome::EdgeRight)
                    g.setWidth(qMax(360.0, m_resizeGeo.width() + d.x()));
                if (m_resizeEdges & WindowChrome::EdgeBottom)
                    g.setHeight(qMax(280.0, m_resizeGeo.height() + d.y()));
                if (m_resizeEdges & WindowChrome::EdgeLeft) {
                    const qreal w =
                        qMax(360.0, m_resizeGeo.width() - d.x());
                    g = QRectF(m_resizeGeo.right() - w, g.y(),
                               w, g.height());
                }
                if (m_resizeEdges & WindowChrome::EdgeTop) {
                    const qreal h =
                        qMax(280.0, m_resizeGeo.height() - d.y());
                    g = QRectF(g.x(), m_resizeGeo.bottom() - h,
                               g.width(), h);
                }
                // The frame follows the mouse NOW; the client is asked to
                // relayout, and whatever it delivers is fitted into the
                // frame (syncToSurface) — no more cropping when it refuses.
                m_resize->setPosition(g.topLeft());
                m_resize->userSize = g.size();
                if (!m_resize->zoomMode)
                    m_resize->surfaceItem()->surface()->requestSize(
                        QSize((int)g.width(),
                              (int)g.height() - WindowChrome::kTitle));
                m_resize->syncToSurface();
                return;
            }
            WindowChrome *chrome = m_comp->chromeAt(m_pos);
            if (chrome && !chrome->inTitle(m_pos - chrome->position())) {
                QWaylandSurfaceItem *item = chrome->surfaceItem();
                seat->sendMouseMoveEvent(item, item->mapFromScene(m_pos),
                                         m_pos);
            }
        }
    }

    void keyEvent(const input_event &ev)
    {
        if (ev.type != EV_KEY || ev.value == 2) // no autorepeat doubling
            return;
        // Print key: pixel-perfect screenshot of the TV desktop.
        if ((ev.code == KEY_SYSRQ || ev.code == KEY_PRINT) && ev.value) {
            if (m_screenshot)
                m_screenshot();
            return;
        }
        QWaylandInputDevice *seat = m_comp->defaultInputDevice();
        if (ev.code == KEY_HOMEPAGE || !seat->keyboardFocus()) {
            if (QWaylandSurface *shell = m_comp->shellSurface())
                seat->setKeyboardFocus(shell);
        }
        // The API wants X-style keycodes (evdev + 8): without the offset,
        // pressing 'l' typed 'a' — exactly eight keys off.
        if (ev.value)
            seat->sendKeyPressEvent(ev.code + 8);
        else
            seat->sendKeyReleaseEvent(ev.code + 8);
    }

    Compositor *m_comp;
    CursorItem *m_cursor;
    DockItem *m_dock;
    std::function<void()> m_screenshot;
    int m_w, m_h;
    QPointF m_pos;
    WindowChrome *m_drag = nullptr;
    QPointF m_dragOffset;
    WindowChrome *m_resize = nullptr;
    int m_resizeEdges = 0;
    QPointF m_resizeStart;
    QRectF m_resizeGeo;
    // QPointer: a crashing app can destroy the surface mid-press — a raw
    // pointer here would dangle and take down all further input handling.
    QPointer<QWaylandSurfaceItem> m_contentPressed;   // CarLife content drag
    struct OpenDevice {
        int fd;
        QSocketNotifier *notifier;
    };
    QHash<QString, OpenDevice> m_open;
};

int main(int argc, char *argv[])
{
    // The GL context comes from lipstick's EGL via the wayland QPA — but we
    // never show a window (QQuickRenderControl renders offscreen), so
    // nothing appears on the phone. There is no usable "offscreen" platform
    // plugin on the device.
    setenv("QT_QPA_PLATFORM", "wayland", 0);
    QGuiApplication app(argc, argv);

    int width = 1280, height = 720, fps = 30;
    for (int i = 1; i < argc - 1; ++i) {
        if (strcmp(argv[i], "--width") == 0)
            width = atoi(argv[++i]);
        else if (strcmp(argv[i], "--height") == 0)
            height = atoi(argv[++i]);
        else if (strcmp(argv[i], "--fps") == 0)
            fps = atoi(argv[++i]);
    }

    // --- shared-memory frame buffer -------------------------------------
    const size_t frameBytes = (size_t)width * height * 4;
    shm_unlink(kShmName);
    int fd = shm_open(kShmName, O_CREAT | O_RDWR, 0600);
    if (fd < 0 || ftruncate(fd, sizeof(ShmHeader) + frameBytes) < 0) {
        if (fd >= 0) close(fd);
        fprintf(stderr, "imira-comp: shm setup failed\n");
        return 1;
    }
    auto *shm = static_cast<uint8_t *>(
        mmap(nullptr, sizeof(ShmHeader) + frameBytes,
             PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0));
    close(fd);
    if (shm == MAP_FAILED) {
        fprintf(stderr, "imira-comp: shm mmap failed\n");
        return 1;
    }
    auto *hdr = reinterpret_cast<ShmHeader *>(shm);
    uint8_t *frame = shm + sizeof(ShmHeader);
    hdr->magic = kMagic;
    hdr->seq = 0;
    hdr->width = width;
    hdr->height = height;

    // --- offscreen Qt Quick scene ---------------------------------------
    QSurfaceFormat format;
    format.setDepthBufferSize(16);
    format.setStencilBufferSize(8);

    QOpenGLContext context;
    context.setFormat(format);
    if (!context.create()) {
        fprintf(stderr, "imira-comp: no GL context\n");
        return 1;
    }

    QOffscreenSurface offscreen;
    offscreen.setFormat(context.format());
    offscreen.create();

    QQuickRenderControl renderControl;
    QQuickWindow window(&renderControl);
    window.setGeometry(0, 0, width, height);
    window.setColor(QColor(16, 24, 32)); // the "desktop" background

    context.makeCurrent(&offscreen);
    renderControl.initialize(&context);

    QOpenGLFramebufferObject fbo(
        width, height, QOpenGLFramebufferObject::CombinedDepthStencil);
    window.setRenderTarget(&fbo);

    // --- the compositor itself ------------------------------------------
    Compositor compositor(&window, width, height);

    // Keyboard layout for the TV clients ("qwerty instead of qwertz"):
    // without an explicit keymap the clients fall back to US. Order:
    // ~/.config/imira/keymap (one word, e.g. "de"), IMIRA_KEYMAP env,
    // the country of $LANG, else US stays.
    {
        QString layout;
        QFile f(QDir::homePath() + QStringLiteral("/.config/imira/keymap"));
        if (f.open(QIODevice::ReadOnly | QIODevice::Text))
            layout = QString::fromUtf8(f.readLine()).trimmed();
        if (layout.isEmpty())
            layout = QString::fromLocal8Bit(qgetenv("IMIRA_KEYMAP"));
        const QString lang = QString::fromLocal8Bit(qgetenv("LANG"));
        if (layout.isEmpty() && lang.length() >= 5
                && lang.at(2) == QLatin1Char('_'))
            layout = lang.mid(3, 2).toLower();
        if (!layout.isEmpty()) {
            QWaylandKeymap keymap(layout);
            compositor.defaultInputDevice()->setKeymap(keymap);
            fprintf(stderr, "imira-comp: keymap '%s'\n",
                    qPrintable(layout));
        }
    }

    // --- dock, TV cursor, external keyboard/pointer ---------------------
    DockItem dock(window.contentItem(), width, height);
    dock.setCompositor(&compositor);
    compositor.setDock(&dock);
    CursorItem cursor(window.contentItem());
    InputManager input(&compositor, &cursor, &dock, width, height,
                       [&]() {
        // Print key: save the current frame, pixel-perfect.
        const QString dir = QDir::homePath()
                            + QStringLiteral("/Pictures/Screenshots");
        QDir().mkpath(dir);
        const QString path = dir + QStringLiteral("/TV_")
            + QDateTime::currentDateTime().toString(
                  QStringLiteral("yyyyMMdd_hhmmss"))
            + QStringLiteral(".png");
        QImage img(frame, width, height, width * 4,
                   QImage::Format_RGBA8888);
        img.mirrored(false, true).save(path);
        fprintf(stderr, "imira-comp: screenshot %s\n", qPrintable(path));
    });
    Q_UNUSED(input);

    // --- render + publish loop ------------------------------------------
    QTimer frameTimer;
    frameTimer.setTimerType(Qt::PreciseTimer);
    frameTimer.setInterval(1000 / fps);
    QObject::connect(&frameTimer, &QTimer::timeout, [&]() {
        context.makeCurrent(&offscreen);
        renderControl.polishItems();
        renderControl.sync();
        renderControl.render();
        context.functions()->glFlush();

        fbo.bind();
        hdr->seq++;                     // odd: writing
        __sync_synchronize();
        context.functions()->glReadPixels(0, 0, width, height, GL_RGBA,
                                          GL_UNSIGNED_BYTE, frame);
        __sync_synchronize();
        hdr->seq++;                     // even: complete
        fbo.release();

        // glFlush only submits the draw. Readback above waits for sampling
        // of imported client buffers to finish. Announce consumption after
        // that boundary, so a native GL map cannot start its next frame
        // while the compositor is still reading the current one.
        compositor.sendFrameCallbacks(compositor.surfaces());
    });
    frameTimer.start();

    // Follow ambience changes for the app backdrop.
    AppBackdrop::refresh();
    QTimer ambienceTimer;
    QObject::connect(&ambienceTimer, &QTimer::timeout, []() { AppBackdrop::refresh(); });
    ambienceTimer.start(3000);

    // Status for the phone app's TV monitor, every 2 s.
    QTimer statusTimer;
    QObject::connect(&statusTimer, &QTimer::timeout,
                     [&compositor]() { compositor.writeStatus(); });
    statusTimer.start(2000);

    // A killed compositor must not leave a stale frame buffer behind — a
    // reader latching onto it would stream one frozen frame forever.
    signal(SIGTERM, requestStop);
    signal(SIGINT, requestStop);
    QTimer shutdownTimer;
    QObject::connect(&shutdownTimer, &QTimer::timeout, &app, [&app]() {
        if (g_stopRequested) app.quit();
    });
    shutdownTimer.start(50);

    fprintf(stderr, "imira-comp: %dx%d@%d on wayland socket imira-comp-0\n",
            width, height, fps);
    int rc = app.exec();
    frameTimer.stop();
    ambienceTimer.stop();
    statusTimer.stop();
    context.makeCurrent(&offscreen);
    renderControl.invalidate();
    fprintf(stderr, "imira-comp: event loop stopped status=%d signal=%d\n", rc, int(g_stopRequested));
    shm_unlink(kShmName);
    return rc;
}
