# Sailplay

Wireless CarPlay phone/source implementation for SailfishOS, with an experimental
wireless Android Auto source backend. CarPlay has been tested on Xiaomi Pad 5
(nabu) and JollaPhone2026 with Toyota HSAE head units.

Sailplay connects over Bluetooth and Wi-Fi to project a dedicated car interface,
with application launching, reverse touch input, music playback controls and a
map/weather/music dashboard. The Sailplay phone app manages the service, car
connection, visible applications and display settings.

The phone app opens the connection guide on first use when projection is idle.
After the disclaimer, the guide walks through car setup, Bluetooth pairing,
Wi-Fi and starting a projection connection. You can finish the guide as soon as
you tap Connect and reopen it from the main page’s pull-down menu.

## Screenshots

| Dashboard | Home |
| :---: | :---: |
| ![Dashboard](screenshots/dashboard.jpg) | ![Home](screenshots/home.jpg) |

| Now Playing | Phone |
| :---: | :---: |
| ![Now Playing](screenshots/now-playing.jpg) | ![Phone](screenshots/phone.jpg) |

## Documentation

- SDK v1 application/session and navigation contracts, Qt/Python bindings, navigation templates and runnable examples. [Application SDK](sdk/README.md)
- [Development status and source layout](DEVELOPMENT.md): implementation status, repository structure and historical version notes.
- [Wireless implementation notes](WIRELESS.md): connection, media and display lifecycle details.
- [Accessory authentication](ACCESSORY_AUTH.md): legacy RSA and alternate P-256 certificate encodings, Honda investigation and validation limits.
- [Instrument navigation](NAVIGATION.md): receiver fields, implementation stages and validation limits.
- [USB history](USB_HISTORY.md): earlier USB transport work.

## Build and device configuration

GitHub Actions builds an aarch64 RPM on pushes and pull requests using the SailfishOS 5.2.0.15 SDK. Download the RPM from the workflow artifacts, or start a build with the manual workflow trigger.

The RPM scripts require the SailfishOS aarch64 SDK, x264 source in `$HOME/x264.tar.gz` and Qt build dependencies. WSL wrapper paths must be adapted to your checkout.

Successful authentication saves a certificate pin for each paired head unit under `/var/lib/sailplay/accessories/`. To include an observed accessory certificate in a custom RPM, generate a local verification pin.

```sh
python3 scripts/export-accessory-pin.py accessory.der diagnostics/corolla-accessory-key.json
```

The RPM recipe includes `diagnostics/corolla-accessory-key.json` as the legacy fallback when that file is present. Configure the target BlueZ device path in `rpm/sailplay.service` for your own paired head unit.

Run the SDK build/package wrapper, then install the resulting RPM. The service starts at boot after installation; configure the device path before starting it on a different head unit.

```sh
export SAILPLAY_HOST=your-tablet-address
export SSHPASS=your-device-password
sh scripts/install-package-from-wsl.sh
```

Root installation uses an interactive `devel-su` password prompt. Device credentials, pairing identities, logs, captures and build outputs are excluded from Git.

### Local-only vehicle Wi-Fi

Wireless CarPlay does not require Internet access, DNS resolution or a SIM card. ConnMan `ready` is sufficient; `online` is not required. If Connect reports an error (including `NoCarrier`), Sailplay checks the actual supplicant association and probes the iAP2-provided CarPlay endpoint bound to that Wi-Fi interface. A verified local connection continues into AirPlay; stale IPs, association to another SSID and unreachable endpoints retain the normal retry path.

## Android Auto

Select **Automatic**, **CarPlay** or **Android Auto** in the phone application's
projection settings and reconnect to apply. Automatic starts both backends and
prefers CarPlay for a head unit advertising both protocols. One session owns the
Wi-Fi handover, display, audio and input at a time.

The new phone-side backend follows DiAuto's WPP and AAP implementations. It
connects to the paired head unit's Bluetooth WPP service, joins the supplied
network through ConnMan and opens the supplied TCP endpoint. The phone acts as
the TLS server inside AAP. Service discovery determines the channel IDs, H.264
resolution, frame rate, audio format and touch coordinates. Media transmission
obeys the receiver's ACK window and starts from an IDR after focus recovery.

Current media support includes H.264 Baseline, PCM playback, and 48 kHz stereo
AAC-LC with raw or ADTS framing. The installation generates a private self-signed
TLS identity. OEM certificate policies and vehicle display and audio output
require receiver testing. Microphone,
phone calls and Android Auto instrument navigation are future integration work.

Host interoperability checks used DiAuto revision `71e6558`, compiling its
original WPP, TLS, service-discovery, control and video-reassembly code with
Android platform adapters. The checks covered both WPP handshake variants,
PCM/AAC media, landscape/portrait video, touch, keys and focus recovery. FFmpeg
decoded the assembled H.264 and captured audio streams.

Device checks on 2026-11-09 used the installed aarch64 RPM on JollaPhone2026
running Sailfish OS 5.3.0.15. Its native compositor, H.264 capture and PulseAudio
producers sent media through an SSH reverse TCP tunnel to the DiAuto JVM
receiver. Landscape PCM, landscape AAC and portrait PCM cases produced 952
independently decoded video frames in total, with decoded test-tone audio and
successful focus/keyframe recovery. Device audio state, UI settings and service
activation were restored. Test resources were cleaned after each case.

Physical wireless checks on 2026-11-11 used JollaPhone2026 and the installed
DAuto 0.3.12 APK on Pixel 3. Sailplay 0.1.1-75 selects the currently connected
receiver and resolves saved Bluetooth identities across adapter renumbering.
Live SDP supplies the receiver's dynamic RFCOMM channel and can reconnect a
verified, paired receiver whose Bluetooth link is down. The packaged service
uses discovery, and the reconnect command uses the same receiver selection.
WPP, ConnMan association, TCP, TLS and hardware-decoded video passed on the
real phones. Connection and network restoration hold the session CPU lease.
Disconnected temporary networks can clear an earlier recovery journal.

The receiver used Native Wireless mode with its existing 2.4 GHz compatibility
setting enabled and overlay permission granted. A stale DAuto receive group
required an application restart during diagnosis. A complementary DAuto
transport/listener source patch is included with its build status.
[DAuto patch](receiver-patches/README.md)

An explicitly selected DiAuto TCP endpoint can also be used on the current
network for protocol testing. Use the address and port reported by the receiver.

```sh
devel-su /bin/sh -c 'python3 /opt/sailplay/scripts/android-auto-phone.py --tcp HU_ADDRESS HU_PORT'
```

## Tests

Run the protocol tests on Linux:

```sh
python3 -m pip install pytest cryptography
python3 -m pytest
python3 -m unittest discover -s tests -p '*unittest.py'
```

The device uses system OpenSSL and PulseAudio; development tests use Python
cryptography. Live display integration checks and device-specific requirements
are described in [WIRELESS.md](WIRELESS.md).

## Donate

If you find Sailplay useful, please consider supporting its development.

- Donate via PayPal. [PayPal](https://www.paypal.com/paypalme/birdzhang)
- Sign up using my AgentRouter referral link. [AgentRouter](https://agentrouter.org/register?aff=1Ze8)

## Acknowledgements

Sailplay builds on and learns from the following projects:

- [Sailife](https://github.com/0312birdzhang/harbour-sailife): the original car launcher, virtual-display and capture pipeline.
- [Imira](https://github.com/JimKnopfIoT/harbour-imira): virtual compositor, screen capture and convergence implementation; also a reference for PulseAudio latency handling.
- [sailfish-weather](https://github.com/sailfishos/sailfish-weather): weather components and the Events view weather integration reference.
- [zzmusic](https://github.com/ZeroX-S/zzmusic): a reference for music artwork handling.
- [SailDroid](https://github.com/ZeroX-S/saidroid-next): Wayland-based Android application runtime used for projecting car-capable Android apps onto the virtual car display.
- [Sailfish Connect](https://github.com/R1tschY/harbour-sailfishconnect): a reference for SailfishOS system integration.
- [DiPlay](https://github.com/shihabal3amri/DiPlay): a CarPlay receiver used for interoperability testing and audio/input investigation.
- The receiver-side references for instrument navigation, lane guidance and CarPlay view areas came from [mib2q-carplay-rgi](https://github.com/luka-dev/mib2q-carplay-rgi).
- [CarDeck](https://github.com/shaonialife/cardeck): wireless CarPlay protocol notes, multi-vehicle iAP2/AirPlay/HID compatibility research and reference.
- [HyperCar](https://github.com/fw867/hypercar): wireless CarPlay protocol reference for telephony audio fallback, RTCP sync/retransmit, QoS, auxiliary/cluster streams, IPv6 mDNS and iAP2 file transfer.
- The Android Auto WPP, AAP, TLS and media implementation follows DiAuto's head-unit code. [DiAuto](https://github.com/shihabal3amri/DiAuto)
- [Qt](https://www.qt.io/) and Sailfish Silica / Amber.Mpris: the application UI, Wayland compositor and music controls.
- [x264](https://www.videolan.org/developers/x264.html): software H.264 video encoding.
- [FFmpeg](https://ffmpeg.org/): AAC audio encoding.
- [Maliit](https://github.com/sailfishos/maliit-framework): the independent car-side keyboard server and Qt input-method connection.
- [PulseAudio](https://www.freedesktop.org/wiki/Software/PulseAudio/): playback routing and monitor capture.
- [BlueZ](https://www.bluez.org/) and [ConnMan](https://git.kernel.org/pub/scm/network/connman/connman.git/): Bluetooth and Wi-Fi integration.
- [OpenSSL](https://www.openssl.org/) and [cryptography](https://cryptography.io/): runtime cryptographic operations and development tests.

## License

GPL-3.0-or-later; see [LICENSE](LICENSE). Upstream components retain their respective licenses and copyright notices.
