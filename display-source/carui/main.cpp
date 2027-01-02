#include "themesettings.h"
#include <QGuiApplication>
#include <QScreen>
#include <zlib.h>
#include <QTranslator>
#include <QLocale>
#include <QQmlApplicationEngine>
#include <QQmlComponent>
#include <QQmlContext>
#include <QUrl>
#include <QQuickWindow>
#include <QQuickView>
#include <QObject>
#include <QProcess>
#include <QProcessEnvironment>
#include <QJsonDocument>
#include <QJsonObject>
#include <QJsonArray>
#include <QTimer>
#include <QFile>
#include <QFileInfo>
#include <QFileSystemWatcher>
#include <QSettings>
#include <QMap>
#include <QRegExp>
#include <QDir>
#include <QDateTime>
#include <QDBusConnection>
#include <QDBusConnectionInterface>
#include <QDBusMessage>
#include <QDBusPendingCall>
#include <QDBusVariant>
#include <QDBusArgument>
#include <QDBusObjectPath>
#include <QDBusPendingCallWatcher>
#include <QDBusPendingReply>
#include <functional>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#include <signal.h>
#include <cerrno>
#include <QVariantList>
#include <QVariantMap>
#include <QStringList>
#include <QHash>
#include <QSet>
#include <QNetworkAccessManager>
#include <QNetworkReply>
#include <QNetworkRequest>
#include <QCryptographicHash>
#include <QSaveFile>
#include <QImage>
#include <QTimer>
#include <algorithm>
#include <cstdio>
#include <sailfishapp.h>
#include "navigationhost.h"
#include "dashboardweather.h"
#include "mapcanvas.h"
#include "contenthost.h"
#include "musichost.h"
#include "diagnosticslogging.h"
#include "inputdismissal.h"
#include "appsupporticon.h"

static const char *kSystemConfig = "/opt/sailplay/carui-apps.conf";
static volatile sig_atomic_t g_stopRequested = 0;

static void requestUiStop(int)
{
    g_stopRequested = 1;
}

struct AppInfo {
    QString category;
    QString appId;
    QString name;
    QString exec;
    QString icon;
};

// An installed application: id = desktop-file basename. fullExec apps run
// their Exec line verbatim ("flatpak-runner com.qq.QQ", "apkd-launcher …" —
// runner-style commands whose arguments matter). Legacy native apps run the
// extracted plain binary. SDK renderers use their companion Sailjail desktop.
struct AvailableApp {
    QString id;
    QString name;
    QString exec;
    QString icon;
    SailplayApplication sdk;
    bool saildroid = false;
    bool saildroidMap = false;
    QString saildroidPackage;
    bool carSupported() const { return sdk.valid || saildroid; }
    bool mapCapable() const {
        return (sdk.valid && sdk.capabilities.contains(QStringLiteral("navigation")))
               || (saildroid && saildroidMap);
    }
};
static QVector<AvailableApp> g_available;

static QString userConfigPath()
{
    return QDir::home().filePath(QStringLiteral(".config/carlife/carui-apps.conf"));
}

static QString recentPath()
{
    return QDir::home().filePath(QStringLiteral(".config/carlife/carui-recent"));
}

// Resolve a desktop Icon= entry to a loadable image path.
static QString resolveIcon(const QString &iconName)
{
    if (iconName.startsWith(QLatin1Char('/')))
        return QFile::exists(iconName) ? iconName : QString();
    if (iconName.isEmpty())
        return QString();
    const QStringList sizes = {
        QStringLiteral("86x86"), QStringLiteral("128x128"),
        QStringLiteral("108x108"), QStringLiteral("172x172"),
        QStringLiteral("512x512")
    };
    for (const QString &s : sizes) {
        const QString p = QStringLiteral("/usr/share/icons/hicolor/") + s
                          + QStringLiteral("/apps/") + iconName
                          + QStringLiteral(".png");
        if (QFile::exists(p))
            return p;
    }
    QDir theme(QStringLiteral("/usr/share/themes/sailfish-default/silica"));
    for (const QString &z : theme.entryList(QStringList() << QStringLiteral("z*"),
                                            QDir::Dirs)) {
        const QString p = theme.filePath(z) + QStringLiteral("/icons/")
                          + iconName + QStringLiteral(".png");
        if (QFile::exists(p))
            return p;
    }
    return QString();
}

static bool parseDesktopFile(const QString &path, QString *name, QString *exec,
                             bool *hidden, QString *icon)
{
    QFile f(path);
    if (!f.open(QIODevice::ReadOnly | QIODevice::Text))
        return false;
    *name = QFileInfo(path).completeBaseName();
    *exec = QString();
    *icon = QString();
    *hidden = false;
    QString logicalId;
    QString translationCatalog;
    QMap<QString, QString> localizedNames;
    bool desktopEntry = false;
    while (!f.atEnd()) {
        QString line = QString::fromUtf8(f.readLine()).trimmed();
        if (line.startsWith(QLatin1Char('#')))
            continue;
        if (line.startsWith(QLatin1Char('['))) {
            desktopEntry = line == QStringLiteral("[Desktop Entry]");
            continue;
        }
        if (!desktopEntry)
            continue;
        int eq = line.indexOf(QLatin1Char('='));
        if (eq < 0)
            continue;
        // some generated desktops (flatpak-runner-autogen) write "Name = x"
        QString key = line.left(eq).trimmed();
        QString val = line.mid(eq + 1).trimmed();
        if (key == QStringLiteral("Name"))
            *name = val;
        else if (key.startsWith(QStringLiteral("Name[")) && key.endsWith(QLatin1Char(']')))
            localizedNames.insert(key.mid(5, key.size() - 6), val);
        else if (key == QStringLiteral("X-MeeGo-Logical-Id"))
            logicalId = val;
        else if (key == QStringLiteral("X-MeeGo-Translation-Catalog"))
            translationCatalog = val;
        else if (key == QStringLiteral("Exec") && exec->isEmpty())
            *exec = val;
        else if (key == QStringLiteral("Icon") && icon->isEmpty())
            *icon = val;
        else if ((key == QStringLiteral("NoDisplay")
                  || key == QStringLiteral("Hidden")) && val == QStringLiteral("true"))
            *hidden = true;
    }
    // Desktop-entry names are localized independently of the application's
    // QML translation catalog. Prefer the current locale, then its language.
    QString locale = QString::fromUtf8(qgetenv("LC_MESSAGES"));
    if (locale.isEmpty()) locale = QLocale::system().name();
    locale.remove(QRegExp(QStringLiteral("\\.[^@]*")));
    const int modifierAt = locale.indexOf(QLatin1Char('@'));
    const QString baseLocale = locale.section(QLatin1Char('@'), 0, 0);
    const QString language = baseLocale.section(QLatin1Char('_'), 0, 0);
    QStringList nameLocales;
    nameLocales << locale << baseLocale;
    if (modifierAt >= 0)
        nameLocales << language + locale.mid(modifierAt);
    nameLocales << language;
    bool hasLocalizedName = false;
    for (const QString &candidate : nameLocales) {
        const QString localized = localizedNames.value(candidate);
        if (!localized.isEmpty()) {
            *name = localized;
            hasLocalizedName = true;
            break;
        }
    }
    if (!hasLocalizedName && !logicalId.isEmpty() && !translationCatalog.isEmpty()) {
        QTranslator translator;
        const QString file = QStringLiteral("/usr/share/translations/")
                           + translationCatalog + QLatin1Char('-') + baseLocale
                           + QStringLiteral(".qm");
        if (translator.load(file)) {
            const QByteArray id = logicalId.toUtf8();
            const QString localized = translator.translate("", id.constData());
            if (!localized.isEmpty())
                *name = localized;
        }
    }
    return !exec->isEmpty();
}

// Native desktops carry an absolute binary in Exec ("sailjail -p x
// /usr/bin/app"); runner-style desktops ("flatpak-runner com.qq.QQ") have
// arguments but no path, and must be executed verbatim.
static bool execIsRunnerStyle(const QString &exec)
{
    QStringList parts = exec.split(QLatin1Char(' '), QString::SkipEmptyParts);
    bool hasPath = false;
    int argc = 0;
    for (const QString &p : parts) {
        if (p.startsWith(QLatin1Char('%')))
            continue;   // desktop field codes
        if (p.startsWith(QLatin1Char('/')))
            hasPath = true;
        argc++;
    }
    return !hasPath && argc > 1;
}

static QString extractBinary(const QString &exec)
{
    QStringList parts = exec.split(QLatin1Char(' '), QString::SkipEmptyParts);
    QString binary = parts.value(0);
    for (int i = parts.count() - 1; i > 0; --i) {
        if (parts.at(i).startsWith(QLatin1Char('/'))) {
            binary = parts.at(i);
            break;
        }
    }
    return binary;
}

static bool saildroidHasCarSdk(const QString &pkg, bool *outIsMap = nullptr)
{
    if (outIsMap) *outIsMap = false;
    if (pkg.isEmpty() || pkg.contains(QLatin1Char('/')) || pkg.contains(QLatin1String("..")))
        return false;
    QString apkPath = QStringLiteral("/home/art/apps/") + pkg + QStringLiteral("/base.apk");
    if (!QFile::exists(apkPath)) {
        QDir verDir(QStringLiteral("/home/art/apps/") + pkg + QStringLiteral("/versions"));
        const QStringList vers = verDir.entryList(QDir::Dirs | QDir::NoDotAndDotDot, QDir::Name);
        for (int i = vers.size() - 1; i >= 0; --i) {
            const QString cand = verDir.filePath(vers[i] + QStringLiteral("/base.apk"));
            if (QFile::exists(cand)) { apkPath = cand; break; }
        }
    }
    QFile f(apkPath);
    if (!f.open(QIODevice::ReadOnly))
        return false;
    // Locate End of Central Directory (EOCD) in the last 65KB of the APK.
    const qint64 fsize = f.size();
    const qint64 tailSize = qMin<qint64>(fsize, 65557);
    if (tailSize < 22 || !f.seek(fsize - tailSize))
        return false;
    const QByteArray tail = f.read(tailSize);
    auto u16 = [](const unsigned char *p) -> quint16 { return quint16(p[0]) | (quint16(p[1]) << 8); };
    auto u32 = [](const unsigned char *p) -> quint32 {
        return quint32(p[0]) | (quint32(p[1]) << 8) | (quint32(p[2]) << 16) | (quint32(p[3]) << 24);
    };
    const unsigned char *td = reinterpret_cast<const unsigned char *>(tail.constData());
    qint64 eocdOff = -1;
    for (qint64 i = tail.size() - 22; i >= 0; --i) {
        if (td[i] == 0x50 && td[i + 1] == 0x4b && td[i + 2] == 0x05 && td[i + 3] == 0x06) {
            eocdOff = i;
            break;
        }
    }
    if (eocdOff < 0)
        return false;
    const quint32 cdSize = u32(td + eocdOff + 12);
    const quint32 cdOffset = u32(td + eocdOff + 16);
    if (cdSize == 0 || qint64(cdOffset) + qint64(cdSize) > fsize || cdSize > 32 * 1024 * 1024)
        return false;
    if (!f.seek(cdOffset))
        return false;
    const QByteArray cd = f.read(cdSize);
    const unsigned char *cdp = reinterpret_cast<const unsigned char *>(cd.constData());
    qint64 pos = 0;
    QByteArray manifest;
    while (pos + 46 <= cd.size()) {
        if (cdp[pos] != 0x50 || cdp[pos + 1] != 0x4b || cdp[pos + 2] != 0x01 || cdp[pos + 3] != 0x02)
            break;
        const quint16 method = u16(cdp + pos + 10);
        const quint32 compSize = u32(cdp + pos + 20);
        const quint32 uncompSize = u32(cdp + pos + 24);
        const quint16 nameLen = u16(cdp + pos + 28);
        const quint16 extraLen = u16(cdp + pos + 30);
        const quint16 commentLen = u16(cdp + pos + 32);
        const quint32 localOff = u32(cdp + pos + 42);
        if (pos + 46 + nameLen > cd.size())
            break;
        if (nameLen == 19 && memcmp(cdp + pos + 46, "AndroidManifest.xml", 19) == 0) {
            if (uncompSize > 8 * 1024 * 1024 || !f.seek(localOff))
                return false;
            const QByteArray lh = f.read(30);
            if (lh.size() < 30)
                return false;
            const unsigned char *lhp = reinterpret_cast<const unsigned char *>(lh.constData());
            const quint16 lNameLen = u16(lhp + 26);
            const quint16 lExtraLen = u16(lhp + 28);
            if (!f.seek(qint64(localOff) + 30 + lNameLen + lExtraLen))
                return false;
            const QByteArray raw = f.read(compSize);
            if (raw.size() != int(compSize))
                return false;
            if (method == 0) {
                manifest = raw;
            } else if (method == 8) {
                manifest.resize(int(uncompSize));
                z_stream zs{};
                zs.next_in = reinterpret_cast<Bytef *>(const_cast<char *>(raw.constData()));
                zs.avail_in = uInt(raw.size());
                zs.next_out = reinterpret_cast<Bytef *>(manifest.data());
                zs.avail_out = uInt(manifest.size());
                if (inflateInit2(&zs, -MAX_WBITS) != Z_OK)
                    return false;
                const int rc = inflate(&zs, Z_FINISH);
                inflateEnd(&zs);
                if (rc != Z_STREAM_END && rc != Z_OK)
                    return false;
            }
            break;
        }
        pos += 46 + nameLen + extraLen + commentLen;
    }
    if (manifest.isEmpty())
        return false;
    const QByteArray lowerUtf8 = manifest.toLower();
    QByteArray utf16Ascii;
    utf16Ascii.reserve(manifest.size() / 2);
    for (int i = 0; i + 1 < manifest.size(); i += 2) {
        const unsigned char lo = static_cast<unsigned char>(manifest[i]);
        const unsigned char hi = static_cast<unsigned char>(manifest[i + 1]);
        if (hi == 0 && lo >= 0x20 && lo < 0x7f)
            utf16Ascii.append(char(lo >= 'A' && lo <= 'Z' ? lo + 32 : lo));
        else
            utf16Ascii.append('\0');
    }
    static const char *const kCarMarkers[] = {
        "com.google.android.gms.car.application",
        "androidx.car.app.carappservice",
        "com.baidu.carlife",
        "baiducarlife",
        "com.miui.carlink",
        "carwith",
        "com.huawei.hicar",
        "com.iccoa.carlink",
        "carlink",
    };
    bool hasCar = false;
    for (const char *marker : kCarMarkers) {
        if (lowerUtf8.contains(marker) || utf16Ascii.contains(marker)) {
            hasCar = true;
            break;
        }
    }
    if (!hasCar)
        return false;
    if (outIsMap) {
        static const char *const kMapMarkers[] = {
            "huawei.intent.action.hicar.map",
            "com.huawei.hicar.map.capability",
            "ucar.service.map_app_service",
            "ucar.service.map_service",
            "com.ucar.intent.category.map_preview",
            "androidx.car.app.category.navigation",
            "android.intent.category.app_maps",
        };
        for (const char *mm : kMapMarkers) {
            if (lowerUtf8.contains(mm) || utf16Ascii.contains(mm)) {
                *outIsMap = true;
                break;
            }
        }
    }
    return true;
}

// System desktops only. User-local ones (~/.local/share/applications)
// include Android App Support / flatpak autogen launchers (e.g. QQ) whose
// rendering goes through the Android container's SurfaceFlinger — imira
// cannot host those surfaces, so skip the whole directory.
static void scanAvailableApps()
{
    g_available.clear();
    const QStringList dirs = {
        QStringLiteral("/usr/share/applications"),
    };
    for (const QString &dn : dirs) {
        QDir dir(dn);
        if (!dir.exists())
            continue;
        const QStringList files = dir.entryList(
            QStringList() << QStringLiteral("*.desktop"), QDir::Files);
        for (const QString &fn : files) {
            if (fn == QStringLiteral("harbour-sailplay.desktop"))
                continue; // The tablet manager is not a projection app.
            QString name, exec, icon;
            bool hidden = false;
            if (!parseDesktopFile(dir.filePath(fn), &name, &exec, &hidden,
                                  &icon))
                continue;
            QSettings desktop(dir.filePath(fn), QSettings::IniFormat);
            const bool carOnly = desktop.value(QStringLiteral("Desktop Entry/X-Sailplay-CarOnly")).toBool();
            if ((hidden && (!carOnly || desktop.value(QStringLiteral("Desktop Entry/Hidden")).toBool())) || name.isEmpty())
                continue;
            // Android App Support applications are rendered by the container's
            // SurfaceFlinger through Jolla's private alien_surface protocol.
            // imira cannot host those surfaces yet, so do not offer launchers
            // that would only open on the phone or interrupt projection.
            if (exec.startsWith(QStringLiteral("apkd-launcher "))
                    || exec == QLatin1String("apkd-launcher"))
                continue;
            AvailableApp a;
            a.id = fn.left(fn.size() - 8);
            // The phone-side configurator is not a projected app. Listing it
            // here would let users recursively launch Sailife on the car UI.
            if (a.id == QLatin1String("harbour-sailife"))
                continue;
            a.name = name;
            a.sdk = SailplayApplication::fromDesktopFile(dir.filePath(fn));
            if (hidden && !a.sdk.valid) continue;
            if (a.sdk.declared && !a.sdk.navigationTemplate() && !a.sdk.mediaTemplate()
                && !a.sdk.contentTemplate() && !a.sdk.renderer())
                continue;
            a.exec = execIsRunnerStyle(exec) ? exec : extractBinary(exec);
            a.icon = resolveIcon(icon);
            int found = -1;
            for (int i = 0; i < g_available.size(); ++i) {
                if (g_available[i].id == a.id) {
                    found = i;
                    break;
                }
            }
            if (found >= 0)
                g_available[found] = a;
            else
                g_available.append(a);
        }
    }
    // Also scan SailDroid per-app desktop launchers in ~/.local/share/applications.
    // Unlike Android App Support (apkd-launcher / alien_surface), SailDroid apps
    // render directly over Wayland (wl_shell + qt_surface_extension + android_wlegl)
    // and can be projected onto imira-comp-0.
    {
        QDir localDir(QDir::home().filePath(QStringLiteral(".local/share/applications")));
        if (localDir.exists()) {
            const QStringList files = localDir.entryList(
                QStringList() << QStringLiteral("org.saildroid.app.*.desktop"), QDir::Files);
            for (const QString &fn : files) {
                QString name, exec, icon;
                bool hidden = false;
                if (!parseDesktopFile(localDir.filePath(fn), &name, &exec, &hidden, &icon))
                    continue;
                if (hidden || name.isEmpty() || !exec.contains(QStringLiteral("saildroid-app")))
                    continue;
                if (exec.contains(QStringLiteral("--manager")))
                    continue;
                const QStringList parts = exec.split(QLatin1Char(' '), QString::SkipEmptyParts);
                QString pkg;
                for (int i = 0; i + 1 < parts.size(); ++i) {
                    if (parts[i] == QLatin1String("--package")) {
                        pkg = parts[i + 1];
                        break;
                    }
                }
                if (pkg.isEmpty())
                    continue;
                AvailableApp a;
                a.id = fn.left(fn.size() - 8);
                a.name = name;
                a.exec = exec;
                a.icon = resolveIcon(icon);
                bool isMap = false;
                a.saildroid = saildroidHasCarSdk(pkg, &isMap);
                a.saildroidMap = isMap;
                a.saildroidPackage = pkg;
                int found = -1;
                for (int i = 0; i < g_available.size(); ++i) {
                    if (g_available[i].id == a.id) { found = i; break; }
                }
                if (found >= 0) g_available[found] = a;
                else g_available.append(a);
            }
        }
    }
    std::sort(g_available.begin(), g_available.end(),
              [](const AvailableApp &a, const AvailableApp &b) {
                  return a.name.compare(b.name, Qt::CaseInsensitive) < 0;
              });
    qInfo("carui: %d installed apps\n", g_available.size());
}

static const AvailableApp *findAvailable(const QString &id)
{
    for (const AvailableApp &a : g_available)
        if (a.id == id)
            return &a;
    return nullptr;
}

static QVector<AppInfo> readApps()
{
    QVector<AppInfo> apps;
    bool sdkSelectionSaved = false;
    QString path = userConfigPath();
    QFile f(QFile::exists(path) ? path : QString::fromLatin1(kSystemConfig));
    const bool readable = f.open(QIODevice::ReadOnly | QIODevice::Text);
    while (readable && !f.atEnd()) {
        QString line = QString::fromUtf8(f.readLine()).trimmed();
        if (line == QStringLiteral("# Sailplay SDK app selection"))
            sdkSelectionSaved = true;
        if (line.isEmpty() || line.startsWith(QLatin1Char('#')))
            continue;
        // appId = everything after the FIRST colon; a missing trailing
        // newline on the last line once glued two lines together here
        int colon = line.indexOf(QLatin1Char(':'));
        if (colon <= 0)
            continue;
        QString category = line.left(colon).trimmed();
        QString appId = line.mid(colon + 1).trimmed();
        if (appId == QStringLiteral("jolla-messages") && findAvailable(QStringLiteral("sailplay-messages")))
            appId = QStringLiteral("sailplay-messages");
        if ((appId == QStringLiteral("voicecall-ui")
             || (appId == QStringLiteral("jolla-contacts")
                 && (category == QStringLiteral("电话") || category == QStringLiteral("電話")
                     || category.compare(QStringLiteral("Phone"), Qt::CaseInsensitive) == 0)))
            && findAvailable(QStringLiteral("sailplay-phone"))) appId = QStringLiteral("sailplay-phone");
        const AvailableApp *a = findAvailable(appId);
        if (!a || a->exec.isEmpty())
            continue;
        AppInfo ai;
        ai.category = category;
        ai.appId = appId;
        ai.name = a->name;
        ai.exec = a->exec;
        ai.icon = a->icon;
        apps.append(ai);
    }
    bool hasSdkApp = false;
    for (const AppInfo &app : apps) {
        const AvailableApp *available = findAvailable(app.appId);
        hasSdkApp = hasSdkApp || (available && available->sdk.valid);
    }
    if (!sdkSelectionSaved && !hasSdkApp) {
        for (const AvailableApp &available : g_available) {
            if (!available.sdk.valid) continue;
            AppInfo app;
            app.category = QStringLiteral("其他");
            app.appId = available.id;
            app.name = available.name;
            app.exec = available.exec;
            app.icon = available.icon;
            apps.append(app);
        }
    }
    return apps;
}

static QString appKey(const QString &appId)
{
    return QString::fromLatin1(appId.toUtf8().toBase64());
}

static QList<QByteArray> processFields(qint64 pid)
{
    QFile stat(QStringLiteral("/proc/%1/stat").arg(pid));
    if (!stat.open(QIODevice::ReadOnly)) return QList<QByteArray>();
    const QByteArray data = stat.readAll();
    return data.mid(data.lastIndexOf(')') + 2).simplified().split(' ');
}

static QByteArray publishAppIdentity(qint64 pid, const QString &appId, bool renderer = false)
{
    const QList<QByteArray> fields = processFields(pid);
    QFile record(QStringLiteral("/run/user/100000/sailplay-app-%1").arg(pid));
    if (fields.size() <= 19 || !record.open(QIODevice::WriteOnly | QIODevice::Truncate)) return QByteArray();
    record.setPermissions(QFile::ReadOwner | QFile::WriteOwner);
    QByteArray identity = appKey(appId).toLatin1() + '\n' + fields[19] + '\n';
    if (renderer) identity.append("renderer\n");
    if (record.write(identity) != identity.size()) return QByteArray();
    return identity;
}

static qint64 rendererProcessId(qint64 supervisor, const QByteArray &started, const QString &executable)
{
    if (started.isEmpty()) return 0;
    const QStringList entries = QDir(QStringLiteral("/proc")).entryList(QDir::Dirs | QDir::NoDotAndDotDot);
    for (const QString &entry : entries) {
        bool valid = false;
        const qint64 pid = entry.toLongLong(&valid);
        if (!valid || pid <= 0) continue;
        QFile command(QStringLiteral("/proc/%1/cmdline").arg(pid));
        if (!command.open(QIODevice::ReadOnly) || command.readAll().split('\0').value(0) != executable.toUtf8()) continue;
        qint64 parent = pid;
        for (int depth = 0; depth < 64 && parent > 1; ++depth) {
            const QList<QByteArray> fields = processFields(parent);
            if (fields.size() <= 19) break;
            if (parent == supervisor) {
                if (fields[19] == started) return pid;
                break;
            }
            parent = fields[1].toLongLong(&valid);
            if (!valid) break;
        }
    }
    return 0;
}

static QStringList splitCommandLine(const QString &line)
{
    QStringList args;
    QString current;
    bool inSingle = false, inDouble = false, escaped = false;
    for (int i = 0; i < line.size(); ++i) {
        const QChar c = line.at(i);
        if (escaped) {
            current.append(c);
            escaped = false;
        } else if (c == QLatin1Char('\\') && !inSingle) {
            escaped = true;
        } else if (c == QLatin1Char('\'') && !inDouble) {
            inSingle = !inSingle;
        } else if (c == QLatin1Char('"') && !inSingle) {
            inDouble = !inDouble;
        } else if (c.isSpace() && !inSingle && !inDouble) {
            if (!current.isEmpty()) {
                args.append(current);
                current.clear();
            }
        } else {
            current.append(c);
        }
    }
    if (!current.isEmpty())
        args.append(current);
    return args;
}

static qint64 launchApp(const QString &appId, const QString &exec)
{
    const QStringList argv = splitCommandLine(exec);
    if (argv.isEmpty())
        return 0;

    QStringList qmlPaths;
    const QString home = QString::fromLocal8Bit(qgetenv("HOME"));
    if (QProcess::execute(QStringLiteral("/usr/bin/python3"),
                          QStringList() << QStringLiteral("/opt/sailplay/scripts/prepare-viewport-compat.py")) == 0) {
        qmlPaths.append(home + QStringLiteral("/.cache/sailplay/viewport-qml"));
    }
    if (appId == QLatin1String("jolla-mediaplayer") &&
        QProcess::execute(QStringLiteral("/usr/bin/python3"),
                          QStringList() << QStringLiteral("/opt/sailplay/scripts/prepare-media-compat.py")) == 0) {
        qmlPaths.append(home + QStringLiteral("/.cache/sailplay/qml"));
    }
    const QString existingQml = QString::fromLocal8Bit(qgetenv("QML2_IMPORT_PATH"));
    if (!existingQml.isEmpty())
        qmlPaths.append(existingQml);

    QStringList envArgs;
    envArgs << QStringLiteral("QT_QPA_PLATFORM=wayland")
            << QStringLiteral("WAYLAND_DISPLAY=imira-comp-0")
            << QStringLiteral("QT_IM_MODULE=Maliit")
            << QStringLiteral("MALIIT_SERVER_ADDRESS=unix:path=/run/user/100000/sailplay-maliit/socket")
            << QStringLiteral("SAILPLAY_NAVIGATION_EXPORT=1")
            << QStringLiteral("DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/100000/dbus/user_bus_socket")
            << (QStringLiteral("CARLIFE_APP_KEY=") + appKey(appId));
    if (!qmlPaths.isEmpty())
        envArgs << (QStringLiteral("QML2_IMPORT_PATH=") + qmlPaths.join(QLatin1Char(':')));
    envArgs << QStringLiteral("--");
    envArgs << argv;

    qint64 pid = 0;
    QProcess::startDetached(QStringLiteral("/usr/bin/env"), envArgs, QString(), &pid);
    // /proc/PID/environ can be inaccessible to a setgid compositor. Publish
    // a per-launch key tied to the process start time, so reused PIDs cannot
    // inherit a stale application identity.
    if (pid > 0) publishAppIdentity(pid, appId);
    return pid;
}

static QVector<AppInfo> g_apps;

// CarPlay-like shell state: dockApps = configured apps ordered by launch
// recency (most recent first); the home grid hides under the app window,
// so carui tracks which app is on screen and every still-running hidden app;
// dock taps switch between them without creating duplicate processes.
static QStringList g_recent;

static void loadRecent()
{
    g_recent.clear();
    QFile f(recentPath());
    if (f.open(QIODevice::ReadOnly | QIODevice::Text)) {
        while (!f.atEnd()) {
            const QString id = QString::fromUtf8(f.readLine()).trimmed();
            if (!id.isEmpty())
                g_recent.append(id);
        }
    }
}

static void saveRecent()
{
    QDir().mkpath(QDir::home().filePath(QStringLiteral(".config/carlife")));
    QFile f(recentPath());
    if (!f.open(QIODevice::WriteOnly | QIODevice::Text | QIODevice::Truncate))
        return;
    for (const QString &id : g_recent)
        f.write(id.toUtf8() + QByteArray("\n"));
}

static void moveToFront(const QString &appId)
{
    g_recent.removeAll(appId);
    g_recent.prepend(appId);
    // keep the file bounded: the dock shows the head of the list anyway
    while (g_recent.size() > 32)
        g_recent.removeLast();
    saveRecent();
}

// The compositor is the unmodified harbour-imira one: head-unit taps arrive
// as a REAL input-device mouse (uinput) and hit the Qt Quick scene, so
// carui must handle its own clicks with a MouseArea in QML. This controller
// is the bridge from QML to the launcher logic and the settings editor.
class CarUiController : public QObject
{
    Q_OBJECT
    Q_PROPERTY(QVariantList tiles READ tiles NOTIFY tilesChanged)
    Q_PROPERTY(QVariantList rows READ rows NOTIFY rowsChanged)
    Q_PROPERTY(QStringList selectedApps READ selectedApps NOTIFY rowsChanged)
    Q_PROPERTY(QVariantList dockApps READ dockApps NOTIFY dockChanged)
    Q_PROPERTY(QString currentApp READ currentApp NOTIFY currentAppChanged)
    Q_PROPERTY(QString packageVersion READ packageVersion CONSTANT)
    Q_PROPERTY(bool serviceRunning READ serviceRunning NOTIFY serviceRunningChanged)
    Q_PROPERTY(QString serviceState READ serviceState NOTIFY serviceRunningChanged)
    Q_PROPERTY(QString serviceError READ serviceError NOTIFY serviceRunningChanged)
    Q_PROPERTY(bool serviceBusy READ serviceBusy NOTIFY serviceRunningChanged)
    Q_PROPERTY(bool loggingEnabled READ loggingEnabled NOTIFY loggingEnabledChanged)
    Q_PROPERTY(int iosVersionIndex READ iosVersionIndex NOTIFY iosVersionChanged)
    Q_PROPERTY(QVariantMap status READ status NOTIFY statusChanged)
    Q_PROPERTY(int resolutionIndex READ resolutionIndex NOTIFY projectionSettingsChanged)
    Q_PROPERTY(int projectionFps READ projectionFps NOTIFY projectionSettingsChanged)
    Q_PROPERTY(QStringList projectionResolutions READ projectionResolutions NOTIFY projectionSettingsChanged)
    Q_PROPERTY(int maximumFps READ maximumFps NOTIFY projectionSettingsChanged)
    Q_PROPERTY(QVariantMap safeAreaInsets READ safeAreaInsets NOTIFY projectionSettingsChanged)
    Q_PROPERTY(int keyboardHeightPercent READ keyboardHeightPercent NOTIFY keyboardHeightPercentChanged)
    Q_PROPERTY(bool nonTouchKeyForwarding READ nonTouchKeyForwarding NOTIFY nonTouchKeyForwardingChanged)
    Q_PROPERTY(bool nonTouchReverseVertical READ nonTouchReverseVertical NOTIFY nonTouchKeyForwardingChanged)
    Q_PROPERTY(bool nonTouchReverseHorizontal READ nonTouchReverseHorizontal NOTIFY nonTouchKeyForwardingChanged)
    Q_PROPERTY(int projectionProtocolIndex READ projectionProtocolIndex NOTIFY projectionProtocolChanged)
    Q_PROPERTY(QString activeProjectionProtocol READ activeProjectionProtocol NOTIFY projectionProtocolChanged)
    Q_PROPERTY(QString projectionConnectionState READ projectionConnectionState NOTIFY projectionProtocolChanged)
    Q_PROPERTY(QVariantMap projectionSession READ projectionSession NOTIFY projectionProtocolChanged)
    Q_PROPERTY(QVariantList savedHeadUnits READ savedHeadUnits NOTIFY projectionProtocolChanged)
    Q_PROPERTY(QVariantList headUnitProfiles READ headUnitProfiles CONSTANT)
    Q_PROPERTY(QString selectedHeadUnitProfileId READ selectedHeadUnitProfileId NOTIFY projectionProtocolChanged)
    Q_PROPERTY(QVariantMap selectedHeadUnitProfile READ selectedHeadUnitProfile NOTIFY projectionProtocolChanged)
    Q_PROPERTY(int audioFormatIndex READ audioFormatIndex NOTIFY projectionProtocolChanged)
    Q_PROPERTY(int videoEncoderIndex READ videoEncoderIndex NOTIFY projectionProtocolChanged)
    Q_PROPERTY(int videoCodecIndex READ videoCodecIndex NOTIFY projectionProtocolChanged)
    Q_PROPERTY(QString drivingSide READ drivingSide NOTIFY projectionProtocolChanged)
    Q_PROPERTY(double dashboardSplitRatio READ dashboardSplitRatio NOTIFY projectionProtocolChanged)
    Q_PROPERTY(bool dashboardMapOnRight READ dashboardMapOnRight NOTIFY projectionProtocolChanged)
    Q_PROPERTY(bool dashboardActive READ dashboardActive NOTIFY currentAppChanged)
    Q_PROPERTY(bool dayTheme READ dayTheme NOTIFY themeSettingsChanged)
    Q_PROPERTY(QString dayStart READ dayStart NOTIFY themeSettingsChanged)
    Q_PROPERTY(QString nightStart READ nightStart NOTIFY themeSettingsChanged)
    Q_PROPERTY(bool followAmbience READ followAmbience NOTIFY themeSettingsChanged)
    Q_PROPERTY(int themeMode READ themeMode NOTIFY themeSettingsChanged)
    Q_PROPERTY(bool musicActive READ musicActive NOTIFY currentAppChanged)
    Q_PROPERTY(bool showMusicLyrics READ showMusicLyrics NOTIFY showMusicLyricsChanged)
    Q_PROPERTY(bool returnToDashboard READ returnToDashboard NOTIFY currentAppChanged)
    Q_PROPERTY(bool hasRememberedMusic READ hasRememberedMusic NOTIFY rememberedMusicChanged)
    Q_PROPERTY(QString lastMusicApp READ lastMusicApp NOTIFY rememberedMusicChanged)
    Q_PROPERTY(QString musicError READ musicError NOTIFY rememberedMusicChanged)
    Q_PROPERTY(QString lastMusicName READ lastMusicName NOTIFY rememberedMusicChanged)
    Q_PROPERTY(bool musicContentAvailable READ musicContentAvailable NOTIFY rememberedMusicChanged)
    Q_PROPERTY(QString dashboardMapApp READ dashboardMapApp NOTIFY dashboardSettingsChanged)
    Q_PROPERTY(QVariantList weatherLocations READ weatherLocations NOTIFY weatherSettingsChanged)
    Q_PROPERTY(QString dashboardWeatherLocation READ dashboardWeatherLocation NOTIFY weatherSettingsChanged)
    Q_PROPERTY(QVariantMap dashboardWeather READ dashboardWeather NOTIFY weatherSettingsChanged)
    Q_PROPERTY(QObject *navigation READ navigation CONSTANT)
    Q_PROPERTY(QObject *content READ content CONSTANT)
    Q_PROPERTY(bool contentActive READ contentActive NOTIFY currentAppChanged)
    Q_PROPERTY(bool navigationActive READ navigationActive NOTIFY currentAppChanged)
    Q_PROPERTY(bool dashboardNavigationTemplate READ dashboardNavigationTemplate NOTIFY dashboardSettingsChanged)

public:
    explicit CarUiController(QObject *parent = nullptr, bool projection = true)
        : QObject(parent), m_projection(projection), m_navigation(new SailplayNavigationHost(QString(), this)),
          m_content(new SailplayContentHost(this)), m_music(new SailplayMusicHost(this))
    {
        m_loggingEnabled = diagnosticLoggingEnabled();
        updateMusicSettings();
        m_dashboardMapSetting = QSettings(dashboardConfigPath(), QSettings::IniFormat).value("Dashboard/map").toString();
        m_weatherLocations = dashboardWeatherLocations();
        connect(this, &CarUiController::currentAppChanged, this, [this]() {
            m_music->setActive(m_musicActive || m_dashboardActive);
            m_content->setActive(contentActive());
            for (auto it = m_renderers.constBegin(); it != m_renderers.constEnd(); ++it) {
                const bool active = it.key() == m_currentApp || (m_dashboardActive && it.key() == dashboardMapApp());
                it.value()->write(active ? "active\n" : "inactive\n");
            }
        });
        // Choosing a track in a music app's browse page returns to the split
        connect(m_music, &SailplayMusicHost::errorOccurred, this, [this](const QString &message) {
            m_musicError = message;
            emit rememberedMusicChanged();
        });
        const QString displayPath = QStringLiteral("/run/sailplay-display.ini");
        auto *displayWatcher = new QFileSystemWatcher(this);
        if (QFileInfo::exists(displayPath)) displayWatcher->addPath(displayPath);
        connect(displayWatcher, &QFileSystemWatcher::fileChanged, this, [this, displayWatcher](const QString &path) {
            const QFileInfo file(path);
            if (file.exists() && !displayWatcher->files().contains(path)) displayWatcher->addPath(path);
            m_displayStamp = file.lastModified();
            emit projectionSettingsChanged();
        });
        QTimer *timer = new QTimer(this);
        connect(timer, &QTimer::timeout, this, [this, displayPath, displayWatcher]() {
            const QDateTime stamp = QFileInfo(userConfigPath()).lastModified();
            if (stamp != m_configStamp)
                reloadConfig();
            updateTheme();
            updateMusicSettings();
            updateServiceState();
            updateReconnectState();
            const bool logging = diagnosticLoggingEnabled();
            if (logging != m_loggingEnabled) {
                m_loggingEnabled = logging;
                emit loggingEnabledChanged();
            }
            const QDateTime dashStamp = QFileInfo(dashboardConfigPath()).lastModified();
            if (dashStamp != m_dashboardStamp) {
                m_dashboardStamp = dashStamp;
                const QString mapSetting = QSettings(dashboardConfigPath(), QSettings::IniFormat).value("Dashboard/map").toString();
                const bool mapChanged = mapSetting != m_dashboardMapSetting;
                m_dashboardMapSetting = mapSetting;
                emit dashboardSettingsChanged();
                emit weatherSettingsChanged();
                if (m_dashboardActive && mapChanged) openDashboard();
            }
            const QVariantList locations = dashboardWeatherLocations();
            if (locations != m_weatherLocations) {
                m_weatherLocations = locations;
                emit weatherSettingsChanged();
            }
            const QDateTime displayStamp = QFileInfo(displayPath).lastModified();
            if (displayStamp != m_displayStamp) {
                if (displayStamp.isValid() && !displayWatcher->files().contains(displayPath))
                    displayWatcher->addPath(displayPath);
                m_displayStamp = displayStamp;
                emit projectionSettingsChanged();
            }
            const QDateTime protocolStamp = QFileInfo(QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini")).lastModified();
            const QDateTime connectionStamp = QFileInfo(QStringLiteral("/run/sailplay-projection.ini")).lastModified();
            if (protocolStamp != m_protocolStamp || connectionStamp != m_connectionStamp) {
                m_protocolStamp = protocolStamp;
                m_connectionStamp = connectionStamp;
                emit projectionProtocolChanged();
            }
        });
        timer->start(1000);
        updateServiceState();
        QTimer *statusTimer = new QTimer(this);
        connect(statusTimer, &QTimer::timeout, this, &CarUiController::updateStatus);
        statusTimer->start(5000);
        updateStatus();
        updateTheme();
    }

    // one tile per config row (a category may appear several times)
    QVariantList tiles() const
    {
        QVariantList l;
        for (const AppInfo &a : g_apps) {
            const AvailableApp *available = findAvailable(a.appId);
            if (!available || !available->carSupported()) continue;
            QVariantMap m;
            m.insert(QStringLiteral("appId"), a.appId);
            m.insert(QStringLiteral("category"), a.category);
            m.insert(QStringLiteral("name"), a.name);
            m.insert(QStringLiteral("icon"), a.icon);
            l.append(m);
        }
        return l;
    }

    // dock: configured apps, most recently used first
    QVariantList dockApps() const
    {
        QVariantList l;
        for (const QString &id : g_recent) {
            const AvailableApp *a = findAvailable(id);
            const bool selected = std::any_of(g_apps.constBegin(), g_apps.constEnd(),
                [&id](const AppInfo &app) { return app.appId == id; });
            if (!a || !a->carSupported() || !selected)
                continue;
            QVariantMap m;
            m.insert(QStringLiteral("appId"), id);
            m.insert(QStringLiteral("name"), a->name);
            m.insert(QStringLiteral("icon"), a->icon);
            l.append(m);
        }
        return l;
    }

    // current editor state: [{category, appId, appName}, …]
    QVariantList rows() const { return m_rows; }
    QStringList selectedApps() const
    {
        QStringList ids;
        for (const QVariant &v : m_rows) {
            const QString id = v.toMap().value(QStringLiteral("appId")).toString();
            const AvailableApp *available = findAvailable(id);
            if (available && available->carSupported() && !ids.contains(id))
                ids.append(id);
        }
        return ids;
    }

    // appId of the app currently on screen ("" = home grid visible)
    QString currentApp() const { return m_currentApp; }
    QString packageVersion() const {
        QFile version(QStringLiteral("/opt/sailplay/version"));
        return version.open(QIODevice::ReadOnly | QIODevice::Text)
            ? QString::fromUtf8(version.readAll()).trimmed() : QStringLiteral("—");
    }
    bool dashboardActive() const { return m_dashboardActive; }
    bool musicActive() const { return m_musicActive; }
    bool returnToDashboard() const { return m_returnToDashboard; }
    static QString dashboardConfigPath() {
        return QDir::homePath() + QStringLiteral("/.config/sailplay/dashboard.ini");
    }
    QVariantList weatherLocations() const { return m_weatherLocations; }
    QString dashboardWeatherLocation() const {
        return QSettings(dashboardConfigPath(), QSettings::IniFormat).value("Dashboard/weatherLocation").toString();
    }
    QVariantMap dashboardWeather() const {
        const QString selected = dashboardWeatherLocation();
        for (const QVariant &value : m_weatherLocations) {
            const QVariantMap row = value.toMap();
            if (row.value("key").toString() == selected) return row;
        }
        return QVariantMap();
    }
    Q_INVOKABLE bool setDashboardWeather(const QString &key) {
        if (!key.isEmpty() && std::none_of(m_weatherLocations.constBegin(), m_weatherLocations.constEnd(),
                [&key](const QVariant &row) { return row.toMap().value("key").toString() == key; })) return false;
        QDir().mkpath(QFileInfo(dashboardConfigPath()).absolutePath());
        QSettings settings(dashboardConfigPath(), QSettings::IniFormat);
        settings.setValue("Dashboard/weatherLocation", key);
        settings.sync();
        if (settings.status() != QSettings::NoError) return false;
        m_dashboardStamp = QFileInfo(dashboardConfigPath()).lastModified();
        emit weatherSettingsChanged();
        return true;
    }
    QString dashboardMapApp() const {
        QSettings s(dashboardConfigPath(), QSettings::IniFormat);
        const QString remembered = s.value(QStringLiteral("Dashboard/map")).toString();
        const AvailableApp *app = findAvailable(remembered);
        if (app && app->mapCapable())
            return remembered;
        for (const QString &id : g_recent) {
            app = findAvailable(id);
            if (app && app->mapCapable())
                return id;
        }
        for (const AvailableApp &available : g_available) {
            if (available.mapCapable())
                return available.id;
        }
        return QString();
    }
    QObject *navigation() const { return m_navigation; }
    QObject *content() const { return m_content; }
    bool contentActive() const {
        return !m_currentApp.isEmpty() && m_currentApp == m_content->applicationId();
    }
    void closeSessions() {
        m_navigation->close();
        m_music->close();
        m_content->close();
    }
    bool navigationActive() const {
        return !m_currentApp.isEmpty() && m_currentApp == m_navigation->applicationId();
    }
    bool dashboardNavigationTemplate() const {
        const AvailableApp *app = findAvailable(dashboardMapApp());
        return app && app->sdk.navigationTemplate();
    }
    bool isMusicApp(const QString &id) const {
        const AvailableApp *available = findAvailable(id);
        if (available && available->sdk.mediaTemplate()) return true;
        if (id == QLatin1String("jolla-mediaplayer")) return true;
        QSettings desktop(QStringLiteral("/usr/share/applications/") + id + QStringLiteral(".desktop"), QSettings::IniFormat);
        if (!desktop.value(QStringLiteral("Desktop Entry/X-Sailplay-BackgroundService")).toString().isEmpty()) return true;
        const QStringList categories = desktop.value(QStringLiteral("Desktop Entry/Categories")).toStringList().join(QLatin1Char(';')).split(QLatin1Char(';'));
        if (categories.contains(QStringLiteral("Music"))
                || (categories.contains(QStringLiteral("Player")) && !categories.contains(QStringLiteral("Video"))
                    && (categories.contains(QStringLiteral("Audio")) || categories.contains(QStringLiteral("AudioVideo"))))) return true;
        // Retain recognition of a previously configured music shortcut,
        // without selecting it as the player or using it for new launches.
        QSettings s(dashboardConfigPath(), QSettings::IniFormat);
        return !id.isEmpty() && id == s.value(QStringLiteral("Dashboard/music")).toString();
    }
    Q_INVOKABLE bool setDashboardApp(const QString &role, const QString &id) {
        const AvailableApp *app = findAvailable(id);
        if (role != QLatin1String("map")
                || (!id.isEmpty() && (!app || !app->mapCapable()))) return false;
        QDir().mkpath(QFileInfo(dashboardConfigPath()).absolutePath());
        QSettings s(dashboardConfigPath(), QSettings::IniFormat);
        if (s.value(QStringLiteral("Dashboard/") + role).toString() == id) return true;
        s.setValue(QStringLiteral("Dashboard/") + role, id); s.sync();
        if (s.status() != QSettings::NoError) {
            m_serviceError = tr("Could not save map selection");
            emit serviceRunningChanged();
            return false;
        }
        m_dashboardStamp = QFileInfo(dashboardConfigPath()).lastModified();
        m_dashboardMapSetting = id;
        emit dashboardSettingsChanged();
        return true;
    }
    static QString themeConfigPath() {
        return SailplayThemeSettings::configPath();
    }
    QString dayStart() const { return m_theme.dayStart(); }
    QString nightStart() const { return m_theme.nightStart(); }
    bool dayTheme() const { return m_theme.dayTheme(); }
    bool followAmbience() const { return m_theme.followAmbience(); }
    int themeMode() const { return m_theme.mode(); }
    Q_INVOKABLE bool setFollowAmbience(bool follow) {
        return setThemeMode(follow ? SailplayThemeSettings::Ambience : SailplayThemeSettings::Custom);
    }
    Q_INVOKABLE bool setThemeMode(int mode) {
        const QStringList modes{QStringLiteral("headlights"), QStringLiteral("ambience"), QStringLiteral("custom")};
        if (mode < 0 || mode >= modes.size()) return false;
        QDir().mkpath(QFileInfo(themeConfigPath()).absolutePath());
        QSettings settings(themeConfigPath(), QSettings::IniFormat);
        settings.setValue(QStringLiteral("Mode"), modes[mode]);
        settings.setValue(QStringLiteral("FollowAmbience"), mode == SailplayThemeSettings::Ambience);
        settings.sync();
        if (settings.status() != QSettings::NoError) return false;
        updateTheme(); return true;
    }
    void updateTheme() {
        if (m_theme.update()) emit themeSettingsChanged();
    }
    Q_INVOKABLE bool setThemeTime(bool daytime, const QString &value) {
        const QTime time = QTime::fromString(value, QStringLiteral("HH:mm"));
        if (!time.isValid()) return false;
        const QString formatted = time.toString(QStringLiteral("HH:mm"));
        if (formatted == (daytime ? nightStart() : dayStart())) return false;
        QDir().mkpath(QFileInfo(themeConfigPath()).absolutePath());
        QSettings settings(themeConfigPath(), QSettings::IniFormat);
        settings.setValue(daytime ? QStringLiteral("DayStart") : QStringLiteral("NightStart"), formatted);
        settings.sync();
        if (settings.status() != QSettings::NoError) return false;
        updateTheme(); return true;
    }
    static QString uiStatePath() {
        return QDir::homePath() + QStringLiteral("/.config/sailplay/ui-state.ini");
    }
    Q_INVOKABLE bool connectionGuideCompleted() const {
        QSettings state(uiStatePath(), QSettings::IniFormat);
        return state.value(QStringLiteral("ConnectionGuideCompleted"), false).toBool();
    }
    Q_INVOKABLE bool completeConnectionGuide() {
        QSettings state(uiStatePath(), QSettings::IniFormat);
        state.setValue(QStringLiteral("ConnectionGuideCompleted"), true);
        state.sync();
        return state.status() == QSettings::NoError;
    }
    bool showMusicLyrics() const { return m_showMusicLyrics; }
    Q_INVOKABLE bool setShowMusicLyrics(bool show) {
        QSettings settings(musicSettingsPath(), QSettings::IniFormat);
        settings.setValue(QStringLiteral("ShowLyrics"), show);
        settings.sync();
        if (settings.status() != QSettings::NoError) return false;
        updateMusicSettings();
        return true;
    }
    void saveShellView(const QString &view) {
        QDir().mkpath(QFileInfo(uiStatePath()).absolutePath());
        QSettings state(uiStatePath(), QSettings::IniFormat);
        state.setValue(QStringLiteral("View"), view); state.sync();
    }
    bool hasRememberedMusic() const {
        QSettings state(uiStatePath(), QSettings::IniFormat);
        return !musicApplicationId(state.value(QStringLiteral("MusicApp")).toString()).isEmpty();
    }
    Q_INVOKABLE bool isLocalMusicService(const QString &service) const {
        if (!service.startsWith(QStringLiteral("org.mpris.MediaPlayer2."))) return false;
        const auto pid = QDBusConnection::sessionBus().interface()->servicePid(service);
        if (!pid.isValid()) return false;
        // BlueZ exports remote Bluetooth devices as MPRIS players, using
        // their host names as Identity. They are not phone music apps.
        const QString executable = QFileInfo(QStringLiteral("/proc/%1/exe").arg(pid.value())).symLinkTarget();
        return QFileInfo(executable).fileName() != QLatin1String("mpris-proxy");
    }
    Q_INVOKABLE QString preferredMusicService(const QStringList &services) const {
        QSettings state(uiStatePath(), QSettings::IniFormat);
        const QString selected = state.value(QStringLiteral("MusicService")).toString();
        if (services.contains(selected) && isLocalMusicService(selected)) return selected;
        return musicServiceForApp(lastMusicApp(), services);
    }
    Q_INVOKABLE QString musicServiceForApp(const QString &appId, const QStringList &services) const {
        for (const QString &service : services) {
            if (!isLocalMusicService(service)) continue;
            QDBusMessage get = QDBusMessage::createMethodCall(service, QStringLiteral("/org/mpris/MediaPlayer2"),
                QStringLiteral("org.freedesktop.DBus.Properties"), QStringLiteral("Get"));
            get << QStringLiteral("org.mpris.MediaPlayer2") << QStringLiteral("DesktopEntry");
            const QDBusMessage reply = QDBusConnection::sessionBus().call(get, QDBus::Block, 500);
            if (reply.type() != QDBusMessage::ReplyMessage || reply.arguments().isEmpty()) continue;
            QString id = qvariant_cast<QDBusVariant>(reply.arguments().first()).variant().toString();
            if (id.endsWith(QStringLiteral(".desktop"))) id.chop(8);
            if (musicApplicationId(id) == appId) return service;
        }
        return QString();
    }
    // An application that declares the SDK "queue" capability serves its
    // own play queue. The lookup is cached because the queue panel polls.
    const AvailableApp *queueProvider(const QString &service) const {
        QString id = m_queueProviders.value(service);
        if (id.isEmpty()) {
            for (const AvailableApp &candidate : g_available) {
                if (!candidate.sdk.valid || !candidate.sdk.capabilities.contains(QStringLiteral("queue"))) continue;
                if (musicServiceForApp(candidate.id, QStringList{service}) != service) continue;
                id = candidate.id;
                m_queueProviders.insert(service, id);
                break;
            }
        }
        const AvailableApp *app = id.isEmpty() ? nullptr : findAvailable(id);
        return app && app->sdk.valid && app->sdk.capabilities.contains(QStringLiteral("queue")) ? app : nullptr;
    }
    Q_INVOKABLE bool playerQueueSupported(const QString &service) const {
        return service == QLatin1String("org.mpris.MediaPlayer2.harbour_mconnect")
            || service.startsWith(QLatin1String("org.mpris.MediaPlayer2.jolla-mediaplayer"))
            || queueProvider(service) != nullptr;
    }
    QStringList queueProviderArguments(const QString &service) const {
        const AvailableApp *app = queueProvider(service);
        return app ? QStringList{app->sdk.service, app->sdk.path} : QStringList();
    }
    QString lastMusicApp() const {
        QSettings state(uiStatePath(), QSettings::IniFormat);
        const QString id = musicApplicationId(state.value(QStringLiteral("MusicApp")).toString());
        return id.isEmpty() ? QStringLiteral("jolla-mediaplayer") : id;
    }
    QString lastMusicName() const {
        const AvailableApp *a = findAvailable(lastMusicApp());
        return a ? a->name : QString();
    }
    // Icon file of the application behind an MPRIS DesktopEntry, or nothing.
    Q_INVOKABLE QString musicAppIcon(const QString &desktopEntry) const {
        QString id = desktopEntry;
        if (id.endsWith(QStringLiteral(".desktop"))) id.chop(8);
        if (id.isEmpty() || id.contains(QLatin1Char('/'))) return QString();
        if (const AvailableApp *app = findAvailable(musicApplicationId(id))) return app->icon;
        QSettings desktop(QStringLiteral("/usr/share/applications/") + id + QStringLiteral(".desktop"), QSettings::IniFormat);
        const QString icon = resolveIcon(desktop.value(QStringLiteral("Desktop Entry/Icon")).toString());
        if (!icon.isEmpty()) return icon;
        // Android App Support players: the launcher is user-local.
        return resolveIcon(appSupportLauncherIcon(id,
            QDir::home().filePath(QStringLiteral(".local/share/applications"))));
    }
    Q_INVOKABLE void rememberMusicPlayer(const QString &service) {
        if (!isLocalMusicService(service)) return;
        // DesktopEntry is optional in MPRIS. Keep the exact selection even
        // for players that cannot be mapped to a launchable desktop file.
        QSettings selection(uiStatePath(), QSettings::IniFormat);
        selection.setValue(QStringLiteral("MusicService"), service); selection.sync();
        QDBusMessage get = QDBusMessage::createMethodCall(service, QStringLiteral("/org/mpris/MediaPlayer2"),
            QStringLiteral("org.freedesktop.DBus.Properties"), QStringLiteral("Get"));
        get << QStringLiteral("org.mpris.MediaPlayer2") << QStringLiteral("DesktopEntry");
        const QDBusMessage reply = QDBusConnection::sessionBus().call(get, QDBus::Block, 500);
        if (reply.type() != QDBusMessage::ReplyMessage || reply.arguments().isEmpty()) return;
        QString id = qvariant_cast<QDBusVariant>(reply.arguments().first()).variant().toString();
        if (id.endsWith(QStringLiteral(".desktop"))) id.chop(8);
        id = musicApplicationId(id);
        if (id.isEmpty()) return;
        attachMusicSession(id);
        QDir().mkpath(QFileInfo(uiStatePath()).absolutePath());
        QSettings state(uiStatePath(), QSettings::IniFormat);
        if (state.value(QStringLiteral("MusicApp")).toString() == id
                && state.value(QStringLiteral("MusicService")).toString() == service) return;
        state.setValue(QStringLiteral("MusicApp"), id);
        state.setValue(QStringLiteral("MusicService"), service); state.sync();
        emit rememberedMusicChanged();
    }
    Q_INVOKABLE void restoreShellView() {
        QSettings state(uiStatePath(), QSettings::IniFormat);
        if (!dashboardMapApp().isEmpty()
                || state.value(QStringLiteral("View")).toString() == QLatin1String("dashboard")) openDashboard();
    }
    Q_INVOKABLE void openDashboard() {
        m_returnToDashboard = true;
        m_musicActive = false;
        if (!m_currentApp.isEmpty()) hideCurrent();
        m_dashboardActive = true;
        saveShellView(QStringLiteral("dashboard"));
        const QString map = dashboardMapApp();
        const AvailableApp *mapApp = findAvailable(map);
        const bool templateMap = mapApp && mapApp->sdk.navigationTemplate();
        writeCmd(QStringLiteral("D %1 %2").arg(map.isEmpty() || templateMap ? QStringLiteral("-") : appKey(map),
                                             QStringLiteral("-")));
        if (templateMap && m_projection) {
            m_navigation->setActive(true);
            m_navigation->open(mapApp->sdk, mapApp->name);
            setDashboardApp(QStringLiteral("map"), map);
        } else {
            m_navigation->setActive(false);
        }
        for (const QString &id : {map}) {
            const AvailableApp *a = findAvailable(id);
            if (!a) continue;
            if (a->sdk.navigationTemplate()) continue;
            if (m_hiddenApps.contains(id) && (!m_appPids.contains(id)
                    || kill(m_appPids.value(id), 0) == 0)) continue;
            const qint64 pid = launchProjectedApp(*a);
            if (pid <= 0) continue;
            m_appPids[id] = pid;
            m_hiddenApps.insert(id);
            setDashboardApp(QStringLiteral("map"), id);
        }
        emit currentAppChanged();
    }
    Q_INVOKABLE void openMusic() {
        rememberShellOrigin();
        if (!m_currentApp.isEmpty()) hideCurrent();
        writeCmd(QStringLiteral("H"));
        m_navigation->setActive(false);
        m_dashboardActive = false;
        m_musicActive = true;
        emit currentAppChanged();
        ensureMusicBackend();
    }
    Q_INVOKABLE void browseMusic() {
        const AvailableApp *app = findAvailable(lastMusicApp());
        if (app && app->sdk.contentTemplate()) openContent(*app);
    }
    bool musicContentAvailable() const {
        const AvailableApp *app = findAvailable(lastMusicApp());
        return app && app->sdk.contentTemplate();
    }
    QString musicError() const { return m_musicError; }
    Q_INVOKABLE bool ensureMusicBackend(const QString &requestedId = QString()) {
        const QString id = requestedId.isEmpty() ? lastMusicApp() : musicApplicationId(requestedId);
        const AvailableApp *available = findAvailable(id);
        if (!available) return false;
        m_musicError.clear();
        QSettings state(uiStatePath(), QSettings::IniFormat);
        if (state.value(QStringLiteral("MusicApp")).toString() != id) {
            state.remove(QStringLiteral("MusicService"));
            state.setValue(QStringLiteral("MusicApp"), id); state.sync();
        }
        emit rememberedMusicChanged();
        attachMusicSession(id);
        if (m_projection && available->sdk.mediaTemplate()) return true;
        const auto names = QDBusConnection::sessionBus().interface()->registeredServiceNames();
        if (names.isValid() && !musicServiceForApp(id, names.value()).isEmpty()) return true;
        QSettings desktop(QStringLiteral("/usr/share/applications/") + id + QStringLiteral(".desktop"), QSettings::IniFormat);
        const QString backend = id == QLatin1String("jolla-mediaplayer")
            ? QStringLiteral("com.jolla.mediaplayer")
            : desktop.value(QStringLiteral("Desktop Entry/X-Sailplay-BackgroundService")).toString();
        if ((!backend.startsWith(QStringLiteral("org.")) && backend != QLatin1String("com.jolla.mediaplayer"))
                || backend.contains(QLatin1Char('/'))) {
            m_musicError = tr("This player needs to be started on the phone once");
            emit rememberedMusicChanged();
            return false;
        }
        QDBusMessage activate = QDBusMessage::createMethodCall(QStringLiteral("org.freedesktop.DBus"),
            QStringLiteral("/org/freedesktop/DBus"), QStringLiteral("org.freedesktop.DBus"),
            QStringLiteral("StartServiceByName"));
        activate << backend << quint32(0);
        auto *watcher = new QDBusPendingCallWatcher(QDBusConnection::sessionBus().asyncCall(activate), this);
        connect(watcher, &QDBusPendingCallWatcher::finished, this, [this, watcher]() {
            const auto reply = watcher->reply();
            if (reply.type() == QDBusMessage::ErrorMessage) {
                m_musicError = tr("Could not start the background player");
                qInfo("carui: background music activation failed: %s\n", reply.errorMessage().toUtf8().constData());
                emit rememberedMusicChanged();
            }
            watcher->deleteLater();
        });
        qInfo("carui: activating background music %s without phone window\n", id.toUtf8().constData());
        return true;
    }
    Q_INVOKABLE void playMusicPlayer(const QString &service, const QUrl &uri = QUrl()) {
        QStringList args{QStringLiteral("/opt/sailplay/scripts/media-control.py"), QStringLiteral("PlayExclusive"), service};
        if (!uri.isEmpty()) args << uri.toString();
        runPlayerProcess(service,args);
    }
    Q_INVOKABLE void playQueueItem(const QString &service, int index, const QString &key, const QString &revision) {
        if (index < 0 || index >= 10000 || key.size()>16384 || revision.size()!=64) return;
        runPlayerProcess(service,QStringList{QStringLiteral("/opt/sailplay/scripts/player-queue.py"),QStringLiteral("play"),service,
            QString::number(index),key,revision} + queueProviderArguments(service));
    }
    void runPlayerProcess(const QString &service, const QStringList &args) {
        if (!service.startsWith(QLatin1String("org.mpris.MediaPlayer2.")) || m_playPending.contains(service)) return;
        m_playPending.insert(service);
        m_musicError.clear(); emit rememberedMusicChanged();
        auto *process = new QProcess(this);
        process->setProcessChannelMode(QProcess::MergedChannels);
        connect(process, static_cast<void(QProcess::*)(int,QProcess::ExitStatus)>(&QProcess::finished), this,
                [this,process,service](int code,QProcess::ExitStatus status) {
            m_playPending.remove(service);
            const QByteArray output=process->readAllStandardOutput();
            const bool success = code == 0 && status == QProcess::NormalExit
                && (output.contains(" delivered to ") || QJsonDocument::fromJson(output).object().value("ok").toBool());
            if (!success) { m_musicError = tr("Could not start playback"); emit rememberedMusicChanged(); }
            emit playerPlaybackFinished(service,success);
            process->deleteLater();
        });
        connect(process,&QProcess::errorOccurred,this,[this,process,service](QProcess::ProcessError error) {
            if (error == QProcess::FailedToStart) {
                m_playPending.remove(service); emit playerPlaybackFinished(service,false); process->deleteLater();
            }
        });
        process->start(QStringLiteral("python3"),args);
        QTimer::singleShot(10000,process,[process]() { if (process->state()!=QProcess::NotRunning) process->kill(); });
    }
    Q_INVOKABLE void requestPlayerQueue(const QString &service) {
        if (!service.startsWith(QLatin1String("org.mpris.MediaPlayer2.")) || m_queuePending.contains(service)) return;
        m_queuePending.insert(service);
        auto *process = new QProcess(this);
        connect(process,static_cast<void(QProcess::*)(int,QProcess::ExitStatus)>(&QProcess::finished),this,
                [this,process,service](int code,QProcess::ExitStatus status) {
            m_queuePending.remove(service);
            const QJsonObject data=QJsonDocument::fromJson(process->readAllStandardOutput()).object();
            const bool error=code!=0 || status!=QProcess::NormalExit || !data.contains("items") || data.value("error").toBool();
            emit playerQueueAvailable(service,data.value("items").toArray().toVariantList(),data.value("index").toInt(-1),
                data.value("revision").toString(),data.value("loading").toBool(),error);
            process->deleteLater();
        });
        connect(process,&QProcess::errorOccurred,this,[this,process,service](QProcess::ProcessError error) {
            if(error==QProcess::FailedToStart) {
                m_queuePending.remove(service);emit playerQueueAvailable(service,{},-1,QString(),false,true);process->deleteLater();
            }
        });
        process->start(QStringLiteral("python3"),QStringList{QStringLiteral("/opt/sailplay/scripts/player-queue.py"),
            QStringLiteral("read"),service} + queueProviderArguments(service));
        QTimer::singleShot(6000,process,[process]() {if(process->state()!=QProcess::NotRunning)process->kill();});
    }
    Q_INVOKABLE QUrl artworkSource(const QUrl &remote, const QUrl &track) {
        if (remote.isLocalFile()) return remote;
        if (!remote.isEmpty() && remote.scheme() != QLatin1String("http")
                && remote.scheme() != QLatin1String("https")) return remote;
        const QString key = (remote.isEmpty() ? track : remote).toString();
        if (key.isEmpty()) return QUrl();
        const QString dir = QDir::homePath() + QStringLiteral("/.cache/sailplay/artwork");
        QDir().mkpath(dir);
        const QString path = dir + QLatin1Char('/') + QString::fromLatin1(
            QCryptographicHash::hash(key.toUtf8(), QCryptographicHash::Sha256).toHex()) + QStringLiteral(".img");
        if (QFileInfo(path).size() > 0) return QUrl::fromLocalFile(path);
        if (m_artworkPending.contains(key)) return QUrl();
        m_artworkPending.insert(key);
        if (remote.isEmpty()) {
            if (!track.isLocalFile()) { m_artworkPending.remove(key); return QUrl(); }
            auto *process = new QProcess(this);
            connect(process, static_cast<void(QProcess::*)(int,QProcess::ExitStatus)>(&QProcess::finished),
                this, [this,process,key,path](int code,QProcess::ExitStatus) {
                    m_artworkPending.remove(key);
                    if (code == 0 && QFileInfo(path).size() > 0)
                        emit artworkAvailable(key,QUrl::fromLocalFile(path));
                    process->deleteLater();
                });
            connect(process, static_cast<void(QProcess::*)(QProcess::ProcessError)>(&QProcess::error),
                this, [this,process,key](QProcess::ProcessError err) {
                    if (err == QProcess::FailedToStart) {
                        m_artworkPending.remove(key);
                        process->deleteLater();
                    }
                });
            process->start(QStringLiteral("python3"), {QStringLiteral("/opt/sailplay/scripts/extract-artwork.py"), track.toLocalFile(),path});
            QTimer::singleShot(5000,process,[process]() { if (process->state()!=QProcess::NotRunning) process->kill(); });
        } else {
            if (!m_artworkNetwork) m_artworkNetwork = new QNetworkAccessManager(this);
            auto *reply = m_artworkNetwork->get(QNetworkRequest(remote));
            connect(reply,&QNetworkReply::downloadProgress,reply,[reply](qint64 bytes,qint64) {
                if (bytes > 8*1024*1024) reply->abort();
            });
            QTimer::singleShot(15000,reply,[reply]() { if (!reply->isFinished()) reply->abort(); });
            connect(reply,&QNetworkReply::finished,this,[this,reply,key,path]() {
                m_artworkPending.remove(key);
                const QByteArray bytes=reply->readAll();
                if (reply->error()==QNetworkReply::NoError && bytes.size()<=8*1024*1024
                        && !QImage::fromData(bytes).isNull()) {
                    QSaveFile file(path);
                    if (file.open(QIODevice::WriteOnly) && file.write(bytes)==bytes.size() && file.commit())
                        emit artworkAvailable(key,QUrl::fromLocalFile(path));
                }
                reply->deleteLater();
            });
        }
        // Bound persistent artwork storage; oldest entries are disposable.
        QDir cache(dir);
        const QFileInfoList files=cache.entryInfoList({QStringLiteral("*.img")},QDir::Files,QDir::Time);
        for (int i=64;i<files.size();++i) QFile::remove(files.at(i).absoluteFilePath());
        return QUrl();
    }
    Q_INVOKABLE QString playerTrackId(const QVariant &value) const {
        // Amber exposes a QDBusObjectPath QVariant to QML. String(value) does
        // not preserve that path on Qt 5.6; unwrap it before crossing to Python.
        if (value.userType() == qMetaTypeId<QDBusObjectPath>())
            return value.value<QDBusObjectPath>().path();
        return value.toString();
    }
    Q_INVOKABLE void requestPlayerLyrics(const QString &service, const QVariant &trackValue, const QString &key) {
        const QString track = playerTrackId(trackValue);
        if (!track.startsWith(QLatin1Char('/'))) return;
        if (!service.startsWith(QLatin1String("org.mpris.MediaPlayer2.")) || m_lyricsPending.contains(key)) return;
        m_lyricsPending.insert(key);
        auto *process = new QProcess(this);
        auto *timeout = new QTimer(process);
        timeout->setSingleShot(true);
        connect(timeout, &QTimer::timeout, process, &QProcess::kill);
        connect(process, static_cast<void(QProcess::*)(int, QProcess::ExitStatus)>(&QProcess::finished), this,
                [this, process, key](int code, QProcess::ExitStatus status) {
            m_lyricsPending.remove(key);
            if (code == 0 && status == QProcess::NormalExit) {
                const QJsonObject data = QJsonDocument::fromJson(process->readAllStandardOutput()).object();
                emit playerLyricsAvailable(key, data.value("lines").toArray().toVariantList(), data.value("offsetMs").toInt(), data.value("plainText").toString());
            } else {
                qWarning("carui: lyrics reader failed exit=%d status=%d: %s", code, int(status),
                    process->readAllStandardError().left(2048).constData());
                emit playerLyricsAvailable(key, QVariantList(), 0, QString());
            }
            process->deleteLater();
        });
        connect(process, &QProcess::errorOccurred, this, [this, process, key](QProcess::ProcessError error) {
            if (error == QProcess::FailedToStart) {
                m_lyricsPending.remove(key);
                emit playerLyricsAvailable(key, QVariantList(), 0, QString());
                process->deleteLater();
            }
        });
        process->start(QStringLiteral("python3"), {QStringLiteral("/opt/sailplay/scripts/player-lyrics.py"), service, track});
        timeout->start(3000);
    }
    Q_INVOKABLE void requestPlayerPosition(const QString &service, const QString &trackKey) {
        if (!service.startsWith(QLatin1String("org.mpris.MediaPlayer2."))) return;
        const QString key = service + QLatin1Char('|') + trackKey;
        if (m_positionPending.contains(key)) return;
        m_positionPending.insert(key);
        QDBusMessage call = QDBusMessage::createMethodCall(service,
            QStringLiteral("/org/mpris/MediaPlayer2"),
            QStringLiteral("org.freedesktop.DBus.Properties"), QStringLiteral("Get"));
        call << QStringLiteral("org.mpris.MediaPlayer2.Player") << QStringLiteral("Position");
        auto *watcher = new QDBusPendingCallWatcher(QDBusConnection::sessionBus().asyncCall(call, 1000), this);
        connect(watcher, &QDBusPendingCallWatcher::finished, this, [this, watcher, service, trackKey, key]() {
            m_positionPending.remove(key);
            const auto reply = watcher->reply();
            if (reply.type() == QDBusMessage::ReplyMessage && !reply.arguments().isEmpty()) {
                bool ok = false;
                const qint64 usec = qvariant_cast<QDBusVariant>(reply.arguments().first()).variant().toLongLong(&ok);
                if (ok && usec >= 0) emit playerPositionAvailable(service, trackKey, double(usec) / 1000000.0);
            }
            watcher->deleteLater();
        });
    }
    Q_INVOKABLE void seekPlayer(const QString &service, const QVariant &track, double seconds) {
        if (!service.startsWith(QLatin1String("org.mpris.MediaPlayer2."))
                || !(seconds >= 0 && seconds < 86400000)) return;
        const QDBusObjectPath trackId(playerTrackId(track));
        if (trackId.path().isEmpty()) return;
        // Send the standard microsecond request directly; the car UI uses
        // seconds after converting Amber millisecond metadata and positions.
        // Retain the drag's track id so a track change is safe.
        QDBusMessage call = QDBusMessage::createMethodCall(service,
            QStringLiteral("/org/mpris/MediaPlayer2"),
            QStringLiteral("org.mpris.MediaPlayer2.Player"), QStringLiteral("SetPosition"));
        call.setArguments({QVariant::fromValue(trackId), QVariant::fromValue(qint64(seconds * 1000000))});
        auto *watcher = new QDBusPendingCallWatcher(QDBusConnection::sessionBus().asyncCall(call), this);
        connect(watcher, &QDBusPendingCallWatcher::finished, this, [watcher]() {
            const QDBusMessage reply = watcher->reply();
            qInfo("carui: MPRIS seek %s\n", reply.type() == QDBusMessage::ErrorMessage
                ? reply.errorMessage().toUtf8().constData() : "accepted");
            watcher->deleteLater();
        });
    }
    Q_INVOKABLE void requestPlayerRates(const QString &service, int requestId) {
        if (!service.startsWith(QLatin1String("org.mpris.MediaPlayer2."))) return;
        QDBusMessage call = QDBusMessage::createMethodCall(service,
            QStringLiteral("/org/mpris/MediaPlayer2"),
            QStringLiteral("org.freedesktop.DBus.Properties"), QStringLiteral("GetAll"));
        call.setArguments({QStringLiteral("org.mpris.MediaPlayer2.Player")});
        auto *watcher = new QDBusPendingCallWatcher(QDBusConnection::sessionBus().asyncCall(call, 1000), this);
        connect(watcher, &QDBusPendingCallWatcher::finished, this, [this, watcher, service, requestId]() {
            QDBusPendingReply<QVariantMap> reply = *watcher;
            watcher->deleteLater();
            if (reply.isError()) return;
            const QVariantMap rates = reply.value();
            emit playerRatesAvailable(service, requestId, rates.value("MaximumRate").toDouble(),
                                      rates.value("Rate").toDouble());
        });
    }
    Q_INVOKABLE void setPlayerRate(const QString &service, double rate) {
        if (!service.startsWith(QLatin1String("org.mpris.MediaPlayer2.")) || !(rate > 0 && rate <= 4.0)) return;
        QDBusMessage call = QDBusMessage::createMethodCall(service,
            QStringLiteral("/org/mpris/MediaPlayer2"),
            QStringLiteral("org.freedesktop.DBus.Properties"), QStringLiteral("Set"));
        call.setArguments({QStringLiteral("org.mpris.MediaPlayer2.Player"), QStringLiteral("Rate"),
            QVariant::fromValue(QDBusVariant(rate))});
        auto *watcher = new QDBusPendingCallWatcher(QDBusConnection::sessionBus().asyncCall(call), this);
        connect(watcher, &QDBusPendingCallWatcher::finished, this, [watcher]() {
            watcher->deleteLater();
        });
    }
    Q_INVOKABLE void resetAudioStream() {
        QFile trigger(QStringLiteral("/tmp/sailplay-audio-reopen"));
        if (trigger.open(QIODevice::WriteOnly | QIODevice::Truncate)) {
            trigger.write("1\n");
            trigger.close();
        }
    }
    bool serviceRunning() const { return m_serviceRunning; }
    QString serviceState() const { return m_serviceState; }
    QString serviceError() const { return m_serviceError; }
    bool serviceBusy() const { return m_serviceBusy; }
    bool loggingEnabled() const { return m_loggingEnabled; }
    int iosVersionIndex() const {
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini"), QSettings::IniFormat);
        const int version = settings.value(QStringLiteral("CarPlay/iosVersion"), 17).toInt();
        return version == 9 ? 0 : version == 27 ? 2 : 1;
    }
    Q_INVOKABLE bool setIosVersion(int index) {
        if (index < 0 || index > 2) return false;
        const int versions[] = {9, 17, 27};
        const QString path = QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini");
        if (!QDir().mkpath(QFileInfo(path).absolutePath())) return false;
        QSettings settings(path, QSettings::IniFormat);
        settings.setValue(QStringLiteral("CarPlay/iosVersion"), versions[index]);
        settings.sync();
        if (settings.status() != QSettings::NoError) return false;
        emit iosVersionChanged();
        return true;
    }
    Q_INVOKABLE bool setLoggingEnabled(bool enabled) {
        const QString path = diagnosticsConfigPath();
        if (!QDir().mkpath(QFileInfo(path).absolutePath())) return false;
        QSettings settings(path, QSettings::IniFormat);
        settings.setValue(QStringLiteral("Diagnostics/enabled"), enabled);
        settings.sync();
        if (settings.status() != QSettings::NoError) return false;
        QFile::setPermissions(path, QFileDevice::ReadOwner | QFileDevice::WriteOwner);
        m_loggingEnabled = enabled;
        emit loggingEnabledChanged();
        qInfo("Sailplay diagnostic collection enabled=%d", enabled);
        return true;
    }
    QVariantMap status() const { return m_status; }
    int resolutionIndex() const {
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/display.ini"), QSettings::IniFormat);
        return qBound(0, settings.value(QStringLiteral("Display/resolutionIndex"), 0).toInt(), 2);
    }
    QStringList projectionResolutions() const {
        QSettings caps(QStringLiteral("/run/sailplay-display.ini"), QSettings::IniFormat);
        const int width = caps.value(QStringLiteral("Display/width"), 0).toInt();
        const int height = caps.value(QStringLiteral("Display/height"), 0).toInt();
        QStringList choices;
        if (width < 320 || height < 240) return choices;
        for (int n : {6, 5, 4})
            choices << QStringLiteral("%1 × %2").arg(width * n / 6 / 2 * 2).arg(height * n / 6 / 2 * 2);
        return choices;
    }
    int maximumFps() const {
        QSettings caps(QStringLiteral("/run/sailplay-display.ini"), QSettings::IniFormat);
        return qBound(1, caps.value(QStringLiteral("Display/maxFPS"), 30).toInt(), 60);
    }
    QVariantMap safeAreaInsets() const {
        QSettings caps(QStringLiteral("/run/sailplay-display.ini"), QSettings::IniFormat);
        caps.sync();
        QSettings user(QDir::homePath() + QStringLiteral("/.config/sailplay/display.ini"), QSettings::IniFormat);
        const int nativeW = caps.value(QStringLiteral("Display/width"), 0).toInt();
        const int nativeH = caps.value(QStringLiteral("Display/height"), 0).toInt();
        auto pick = [&](const QString &key) {
            if (user.contains(key)) return qMax(0, user.value(key, 0).toInt());
            return qMax(0, caps.value(key, 0).toInt());
        };
        QVariantMap map;
        map.insert(QStringLiteral("left"), pick(QStringLiteral("Display/safeLeft")));
        map.insert(QStringLiteral("top"), pick(QStringLiteral("Display/safeTop")));
        map.insert(QStringLiteral("right"), pick(QStringLiteral("Display/safeRight")));
        map.insert(QStringLiteral("bottom"), pick(QStringLiteral("Display/safeBottom")));
        map.insert(QStringLiteral("nativeWidth"), nativeW);
        map.insert(QStringLiteral("nativeHeight"), nativeH);
        map.insert(QStringLiteral("widthPhysical"), qMax(0, caps.value(QStringLiteral("Display/widthPhysical"), 0).toInt()));
        map.insert(QStringLiteral("heightPhysical"), qMax(0, caps.value(QStringLiteral("Display/heightPhysical"), 0).toInt()));
        return map;
    }
    int projectionFps() const {
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/display.ini"), QSettings::IniFormat);
        return qMin(settings.value(QStringLiteral("Display/fps"), 30).toInt() == 60 ? 60 : 30, maximumFps());
    }
    // Height of the car keyboard's keys in percent of the display height; the
    // compositor (imira-comp.cpp, keyboardShrink) reads the same key each time the
    // keyboard opens and clamps it to the same range.
    static int clampKeyboardHeightPercent(const QVariant &value) {
        bool ok = false;
        const int percent = value.toInt(&ok);
        return ok ? qBound(25, percent, 80) : 40;
    }
    int keyboardHeightPercent() const {
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/display.ini"), QSettings::IniFormat);
        return clampKeyboardHeightPercent(settings.value(QStringLiteral("Keyboard/heightPercent"), 40));
    }
    Q_INVOKABLE void setKeyboardHeightPercent(int percent) {
        percent = clampKeyboardHeightPercent(percent);
        if (percent == keyboardHeightPercent()) return;
        QDir().mkpath(QDir::homePath() + QStringLiteral("/.config/sailplay"));
        const QString path = QDir::homePath() + QStringLiteral("/.config/sailplay/display.ini");
        QSettings settings(path, QSettings::IniFormat);
        const QString key = QStringLiteral("Keyboard/heightPercent");
        const QVariant previous = settings.value(key);
        settings.setValue(key, percent);
        settings.sync();
        if (settings.status() != QSettings::NoError) {
            // Take the unsaved value out of QSettings' in-process cache again, so the
            // getter (and a later sync) see the stored value, and the controls follow it.
            if (previous.isValid()) settings.setValue(key, previous); else settings.remove(key);
            m_serviceError = tr("Could not save the car keyboard size");
            emit serviceRunningChanged();
            emit keyboardHeightPercentChanged();
            return;
        }
        QFile::setPermissions(path, QFileDevice::ReadOwner | QFileDevice::WriteOwner);
        emit keyboardHeightPercentChanged();
    }
    bool nonTouchKeyForwarding() const {
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/display.ini"), QSettings::IniFormat);
        return settings.value(QStringLiteral("Input/nonTouchKeys"), false).toBool();
    }
    bool nonTouchReverseVertical() const {
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/display.ini"), QSettings::IniFormat);
        return settings.value(QStringLiteral("Input/reverseVertical"), false).toBool();
    }
    bool nonTouchReverseHorizontal() const {
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/display.ini"), QSettings::IniFormat);
        return settings.value(QStringLiteral("Input/reverseHorizontal"), false).toBool();
    }
    bool saveInputFlag(const QString &key, bool enabled) {
        QDir().mkpath(QDir::homePath() + QStringLiteral("/.config/sailplay"));
        const QString path = QDir::homePath() + QStringLiteral("/.config/sailplay/display.ini");
        QSettings settings(path, QSettings::IniFormat);
        const QVariant previous = settings.value(key);
        settings.setValue(key, enabled);
        settings.sync();
        if (settings.status() != QSettings::NoError) {
            if (previous.isValid()) settings.setValue(key, previous); else settings.remove(key);
            emit nonTouchKeyForwardingChanged();
            return false;
        }
        QFile::setPermissions(path, QFileDevice::ReadOwner | QFileDevice::WriteOwner);
        emit nonTouchKeyForwardingChanged();
        return true;
    }
    Q_INVOKABLE bool setNonTouchKeyForwarding(bool enabled) {
        if (enabled == nonTouchKeyForwarding()) return true;
        return saveInputFlag(QStringLiteral("Input/nonTouchKeys"), enabled);
    }
    Q_INVOKABLE bool setNonTouchReverseVertical(bool enabled) {
        if (enabled == nonTouchReverseVertical()) return true;
        return saveInputFlag(QStringLiteral("Input/reverseVertical"), enabled);
    }
    Q_INVOKABLE bool setNonTouchReverseHorizontal(bool enabled) {
        if (enabled == nonTouchReverseHorizontal()) return true;
        return saveInputFlag(QStringLiteral("Input/reverseHorizontal"), enabled);
    }
    Q_INVOKABLE void setProjectionSettings(int index, int fps) {
        if (index < 0 || index > 2 || fps < 1 || fps > 60) return;
        QDir().mkpath(QDir::homePath() + QStringLiteral("/.config/sailplay"));
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/display.ini"), QSettings::IniFormat);
        settings.setValue(QStringLiteral("Display/resolutionIndex"), index);
        settings.setValue(QStringLiteral("Display/fps"), qMin(fps, maximumFps()));
        settings.sync();
        if (settings.status() != QSettings::NoError) {
            m_serviceError = tr("Could not save projection settings");
            emit serviceRunningChanged();
        }
        emit projectionSettingsChanged();
    }

    Q_INVOKABLE void returnToCar()
    {
        // Never block the GUI when no media session owns the command pipe.
        int fd = ::open("/run/sailplay/sailplay-ui-command", O_WRONLY | O_NONBLOCK | O_NOFOLLOW);
        if (fd < 0) {
            qInfo("carui: return-to-car pipe open failed errno=%d\n", errno);
            return;
        }
        const char command[] = "return-car\n";
        const ssize_t written = ::write(fd, command, sizeof(command) - 1);
        if (written != sizeof(command) - 1)
            qInfo("carui: return-to-car pipe write failed errno=%d\n", errno);
        else
            qInfo("carui: return-to-car command queued\n");
        ::close(fd);
    }

    int projectionProtocolIndex() const
    {
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini"), QSettings::IniFormat);
        const QStringList protocols = {QStringLiteral("auto"), QStringLiteral("carplay"), QStringLiteral("android-auto")};
        return qMax(0, protocols.indexOf(settings.value(QStringLiteral("Projection/protocol"), QStringLiteral("auto")).toString()));
    }

    QString projectionConnectionState() const
    {
        QSettings state(QStringLiteral("/run/sailplay-projection.ini"), QSettings::IniFormat);
        return state.value(QStringLiteral("Projection/state"), QStringLiteral("idle")).toString();
    }

    QString activeProjectionProtocol() const
    {
        if (projectionConnectionState() == QStringLiteral("idle")) return QString();
        QSettings state(QStringLiteral("/run/sailplay-projection.ini"), QSettings::IniFormat);
        const QString protocol = state.value(QStringLiteral("Projection/protocol")).toString();
        if (protocol == QStringLiteral("carplay")) return QStringLiteral("CarPlay");
        if (protocol == QStringLiteral("android-auto")) return QStringLiteral("Android Auto");
        return QString();
    }

    QVariantMap projectionSession() const
    {
        QVariantMap map;
        QSettings state(QStringLiteral("/run/sailplay-projection.ini"), QSettings::IniFormat);
        state.setIniCodec("UTF-8");
        state.beginGroup(QStringLiteral("Projection"));
        map.insert(QStringLiteral("state"), state.value(QStringLiteral("state"), QStringLiteral("idle")).toString());
        map.insert(QStringLiteral("protocol"), state.value(QStringLiteral("protocol")).toString());
        map.insert(QStringLiteral("connectedAt"), state.value(QStringLiteral("connectedAt"), 0).toLongLong());
        map.insert(QStringLiteral("deviceName"), state.value(QStringLiteral("deviceName")).toString());
        map.insert(QStringLiteral("deviceModel"), state.value(QStringLiteral("deviceModel")).toString());
        map.insert(QStringLiteral("stage"), state.value(QStringLiteral("stage")).toString());
        map.insert(QStringLiteral("controlReady"), state.value(QStringLiteral("controlReady"), 0).toInt() != 0);
        map.insert(QStringLiteral("videoReady"), state.value(QStringLiteral("videoReady"), 0).toInt() != 0);
        map.insert(QStringLiteral("audioReady"), state.value(QStringLiteral("audioReady"), 0).toInt() != 0);
        map.insert(QStringLiteral("declaredDisplay"), state.value(QStringLiteral("declaredDisplay")).toString());
        map.insert(QStringLiteral("outputDisplay"), state.value(QStringLiteral("outputDisplay")).toString());
        map.insert(QStringLiteral("videoFps"), state.value(QStringLiteral("videoFps")).toString());
        map.insert(QStringLiteral("videoBitrateMbps"), state.value(QStringLiteral("videoBitrateMbps")).toString());
        map.insert(QStringLiteral("videoFrames"), state.value(QStringLiteral("videoFrames")).toString());
        map.insert(QStringLiteral("audioBitrateMbps"), state.value(QStringLiteral("audioBitrateMbps")).toString());
        map.insert(QStringLiteral("audioPackets"), state.value(QStringLiteral("audioPackets")).toString());
        state.endGroup();
        return map;
    }

    QVariantList savedHeadUnits() const
    {
        QFile file(QDir::homePath() + QStringLiteral("/.config/sailplay/headunits.json"));
        if (!file.open(QIODevice::ReadOnly)) return QVariantList();
        const QJsonDocument doc = QJsonDocument::fromJson(file.readAll());
        if (!doc.isArray()) return QVariantList();
        return doc.array().toVariantList();
    }

    QVariantList headUnitProfiles() const
    {
        const QStringList candidates = {
            QStringLiteral("/opt/sailplay/carui/headunit-profiles.json"),
            QCoreApplication::applicationDirPath() + QStringLiteral("/headunit-profiles.json")
        };
        for (const QString &path : candidates) {
            QFile file(path);
            if (!file.open(QIODevice::ReadOnly)) continue;
            const QJsonDocument doc = QJsonDocument::fromJson(file.readAll());
            if (doc.isArray()) return doc.array().toVariantList();
        }
        return QVariantList();
    }

    QString selectedHeadUnitProfileId() const
    {
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini"), QSettings::IniFormat);
        return settings.value(QStringLiteral("Projection/headUnitProfile"), QStringLiteral("generic")).toString();
    }

    QVariantMap selectedHeadUnitProfile() const
    {
        const QString currentId = selectedHeadUnitProfileId();
        const QVariantList profiles = headUnitProfiles();
        for (const QVariant &item : profiles) {
            const QVariantMap map = item.toMap();
            if (map.value(QStringLiteral("id")).toString() == currentId)
                return map;
        }
        return profiles.isEmpty() ? QVariantMap() : profiles.first().toMap();
    }

    Q_INVOKABLE void setHeadUnitProfile(const QString &profileId)
    {
        if (profileId.trimmed().isEmpty()) return;
        QDir().mkpath(QDir::homePath() + QStringLiteral("/.config/sailplay"));
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini"), QSettings::IniFormat);
        settings.setValue(QStringLiteral("Projection/headUnitProfile"), profileId.trimmed());
        settings.sync();
        emit projectionProtocolChanged();
    }

    int audioFormatIndex() const
    {
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini"), QSettings::IniFormat);
        const QStringList fmts = {QStringLiteral("auto"), QStringLiteral("pcm"), QStringLiteral("aac")};
        return qMax(0, fmts.indexOf(settings.value(QStringLiteral("Projection/audioFormat"), QStringLiteral("auto")).toString()));
    }

    Q_INVOKABLE void setAudioFormat(int index)
    {
        if (index < 0 || index > 2) return;
        QDir().mkpath(QDir::homePath() + QStringLiteral("/.config/sailplay"));
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini"), QSettings::IniFormat);
        const QStringList fmts = {QStringLiteral("auto"), QStringLiteral("pcm"), QStringLiteral("aac")};
        settings.setValue(QStringLiteral("Projection/audioFormat"), fmts.at(index));
        settings.sync();
        emit projectionProtocolChanged();
    }

    int videoEncoderIndex() const
    {
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini"), QSettings::IniFormat);
        const QStringList encs = {QStringLiteral("auto"), QStringLiteral("droidmedia"), QStringLiteral("x264")};
        return qMax(0, encs.indexOf(settings.value(QStringLiteral("Projection/videoEncoder"), QStringLiteral("auto")).toString()));
    }

    Q_INVOKABLE void setVideoEncoder(int index)
    {
        if (index < 0 || index > 2) return;
        QDir().mkpath(QDir::homePath() + QStringLiteral("/.config/sailplay"));
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini"), QSettings::IniFormat);
        const QStringList encs = {QStringLiteral("auto"), QStringLiteral("droidmedia"), QStringLiteral("x264")};
        settings.setValue(QStringLiteral("Projection/videoEncoder"), encs.at(index));
        settings.sync();
        emit projectionProtocolChanged();
    }

    int videoCodecIndex() const
    {
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini"), QSettings::IniFormat);
        return settings.value(QStringLiteral("Projection/videoCodec"), QStringLiteral("h264")).toString() == QStringLiteral("hevc") ? 1 : 0;
    }

    Q_INVOKABLE void setVideoCodec(int index)
    {
        if (index < 0 || index > 1) return;
        QDir().mkpath(QDir::homePath() + QStringLiteral("/.config/sailplay"));
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini"), QSettings::IniFormat);
        settings.setValue(QStringLiteral("Projection/videoCodec"), index == 1 ? QStringLiteral("hevc") : QStringLiteral("h264"));
        settings.sync();
        emit projectionProtocolChanged();
    }

    QString drivingSide() const
    {
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini"), QSettings::IniFormat);
        const QString side = settings.value(QStringLiteral("Projection/drivingSide"), QStringLiteral("left")).toString();
        return side == QStringLiteral("right") ? QStringLiteral("right") : QStringLiteral("left");
    }

    Q_INVOKABLE void setDrivingSide(const QString &side)
    {
        const QString normalized = (side == QStringLiteral("right")) ? QStringLiteral("right") : QStringLiteral("left");
        QDir().mkpath(QDir::homePath() + QStringLiteral("/.config/sailplay"));
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini"), QSettings::IniFormat);
        settings.setValue(QStringLiteral("Projection/drivingSide"), normalized);
        settings.sync();
        emit projectionProtocolChanged();
    }

    double dashboardSplitRatio() const
    {
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini"), QSettings::IniFormat);
        const double ratio = settings.value(QStringLiteral("Projection/dashboardSplitRatio"), 0.65).toDouble();
        return qBound(0.35, ratio, 0.78);
    }

    Q_INVOKABLE void setDashboardSplitRatio(double ratio)
    {
        const double clamped = qBound(0.35, ratio, 0.78);
        QDir().mkpath(QDir::homePath() + QStringLiteral("/.config/sailplay"));
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini"), QSettings::IniFormat);
        settings.setValue(QStringLiteral("Projection/dashboardSplitRatio"), clamped);
        settings.sync();
        emit projectionProtocolChanged();
    }

    bool dashboardMapOnRight() const
    {
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini"), QSettings::IniFormat);
        return settings.value(QStringLiteral("Projection/dashboardMapOnRight"), false).toBool();
    }

    Q_INVOKABLE void setDashboardMapOnRight(bool mapOnRight)
    {
        QDir().mkpath(QDir::homePath() + QStringLiteral("/.config/sailplay"));
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini"), QSettings::IniFormat);
        settings.setValue(QStringLiteral("Projection/dashboardMapOnRight"), mapOnRight);
        settings.sync();
        emit projectionProtocolChanged();
    }

    Q_INVOKABLE void forgetHeadUnit(const QString &name)
    {
        const QString path = QDir::homePath() + QStringLiteral("/.config/sailplay/headunits.json");
        QFile file(path);
        if (!file.open(QIODevice::ReadOnly)) return;
        const QJsonDocument doc = QJsonDocument::fromJson(file.readAll());
        file.close();
        if (!doc.isArray()) return;
        QJsonArray kept;
        for (const QJsonValue &val : doc.array()) {
            const QJsonObject obj = val.toObject();
            if (obj.value(QStringLiteral("name")).toString() != name)
                kept.append(obj);
        }
        if (file.open(QIODevice::WriteOnly | QIODevice::Truncate)) {
            file.write(QJsonDocument(kept).toJson(QJsonDocument::Indented));
            file.close();
        }
        emit projectionProtocolChanged();
    }

    Q_INVOKABLE bool clearPairingCache()
    {
        bool ok = true;
        const QStringList paths = {
            QStringLiteral("/tmp/sailplay-airplay-identity.json"),
            QDir::homePath() + QStringLiteral("/.config/sailplay/headunits.json")
        };
        for (const QString &p : paths) {
            if (QFile::exists(p) && !QFile::remove(p))
                ok = false;
        }
        emit projectionProtocolChanged();
        return ok;
    }

    Q_INVOKABLE QString exportDiagnosticLog()
    {
        const QString dirPath = QDir::homePath() + QStringLiteral("/Documents");
        QDir().mkpath(dirPath);
        const QString filePath = dirPath + QStringLiteral("/sailplay-diag-")
            + QDateTime::currentDateTime().toString(QStringLiteral("yyyyMMdd-HHmmss"))
            + QStringLiteral(".log");
        QFile out(filePath);
        if (!out.open(QIODevice::WriteOnly | QIODevice::Truncate))
            return QString();
        out.write("=== Sailplay Session State ===\n");
        QFile stateFile(QStringLiteral("/run/sailplay-projection.ini"));
        if (stateFile.open(QIODevice::ReadOnly)) {
            out.write(stateFile.readAll());
            out.write("\n");
        }
        QDir logDir(QStringLiteral("/var/lib/sailplay/logs"));
        const QFileInfoList logFiles = logDir.entryInfoList(
            QStringList() << QStringLiteral("*.log") << QStringLiteral("*.log.*"),
            QDir::Files | QDir::Readable,
            QDir::Time);
        int exportedCount = 0;
        const qint64 maxBytesPerFile = 512 * 1024;
        for (const QFileInfo &fi : logFiles) {
            if (exportedCount >= 8) break;
            QFile f(fi.absoluteFilePath());
            if (!f.open(QIODevice::ReadOnly)) continue;
            out.write(QStringLiteral("\n=== %1 (%2 bytes) ===\n")
                .arg(fi.fileName()).arg(fi.size()).toUtf8());
            if (f.size() > maxBytesPerFile) {
                f.seek(f.size() - maxBytesPerFile);
                out.write("...[truncated to last 512 KB]...\n");
            }
            out.write(f.readAll());
            out.write("\n");
            f.close();
            exportedCount++;
        }
        if (exportedCount == 0) {
            out.write("\n=== sailplay.service journal (last 200 lines) ===\n");
            QProcess proc;
            proc.start(QStringLiteral("/bin/journalctl"),
                       QStringList() << QStringLiteral("-u") << QStringLiteral("sailplay.service")
                                     << QStringLiteral("-n") << QStringLiteral("200")
                                     << QStringLiteral("--no-pager"));
            if (proc.waitForFinished(5000)) {
                out.write(proc.readAllStandardOutput());
                out.write(proc.readAllStandardError());
            }
        }
        out.close();
        return filePath;
    }

    Q_INVOKABLE void setProjectionProtocol(int index)
    {
        if (index < 0 || index > 2) return;
        QDir().mkpath(QDir::homePath() + QStringLiteral("/.config/sailplay"));
        QSettings settings(QDir::homePath() + QStringLiteral("/.config/sailplay/projection.ini"), QSettings::IniFormat);
        const QStringList protocols = {QStringLiteral("auto"), QStringLiteral("carplay"), QStringLiteral("android-auto")};
        settings.setValue(QStringLiteral("Projection/protocol"), protocols.at(index));
        settings.sync();
        if (settings.status() != QSettings::NoError) {
            m_serviceError = tr("Could not save projection settings");
            emit serviceRunningChanged();
        }
        emit projectionProtocolChanged();
    }

    Q_INVOKABLE void setServiceRunning(bool running)
    {
        controlService(running ? QStringLiteral("StartUnit") : QStringLiteral("StopUnit"));
    }

    Q_INVOKABLE void connectCar() {
        controlService(QStringLiteral("StartUnit"), QStringLiteral("sailplay-reconnect.service"));
    }

    Q_INVOKABLE void openConnectionSettings(bool bluetooth)
    {
        QDBusMessage call = QDBusMessage::createMethodCall(QStringLiteral("com.jolla.settings"),
            QStringLiteral("/com/jolla/settings/ui"), QStringLiteral("com.jolla.settings.ui"),
            QStringLiteral("showPage"));
        call << (bluetooth ? QStringLiteral("system_settings/connectivity/bluetooth")
                           : QStringLiteral("system_settings/connectivity/wlan"));
        auto *watcher = new QDBusPendingCallWatcher(QDBusConnection::sessionBus().asyncCall(call), this);
        connect(watcher, &QDBusPendingCallWatcher::finished, this, [this, watcher]() {
            const QDBusMessage reply = watcher->reply();
            if (reply.type() == QDBusMessage::ErrorMessage) {
                qWarning() << "Could not open connection settings:" << reply.errorMessage();
                emit connectionSettingsOpenFailed();
            }
            watcher->deleteLater();
        });
    }

    void controlService(const QString &method, const QString &unit = QStringLiteral("sailplay.service"))
    {
        if (m_serviceBusy) return;
        m_serviceBusy = true;
        m_serviceError.clear();
        emit serviceRunningChanged();
        QDBusMessage call = QDBusMessage::createMethodCall(
            QStringLiteral("org.freedesktop.systemd1"),
            QStringLiteral("/org/freedesktop/systemd1"),
            QStringLiteral("org.freedesktop.systemd1.Manager"),
            method);
        call << unit << QStringLiteral("replace");
        auto *watcher = new QDBusPendingCallWatcher(QDBusConnection::systemBus().asyncCall(call), this);
        connect(watcher, &QDBusPendingCallWatcher::finished, this, [this, watcher, unit]() {
            const QDBusMessage reply = watcher->reply();
            m_serviceBusy = false;
            if (reply.type() == QDBusMessage::ErrorMessage)
                m_serviceError = reply.errorMessage();
            else if (unit == QStringLiteral("sailplay-reconnect.service")) {
                m_reconnectPending = true;
                m_serviceBusy = true;
            }
            emit serviceRunningChanged();
            watcher->deleteLater();
            updateServiceState();
        });
    }

    Q_INVOKABLE void reloadConfig()
    {
        scanAvailableApps();
        g_apps = readApps();
        // recency entries for apps that no longer resolve are dead weight
        QStringList valid;
        for (const QString &id : g_recent) {
            if (findAvailable(id) && !valid.contains(id))
                valid.append(id);
        }
        for (const AppInfo &a : g_apps) {
            if (!valid.contains(a.appId))
                valid.append(a.appId);
        }
        g_recent = valid;
        m_rows.clear();
        for (const AppInfo &a : g_apps) {
            QVariantMap m;
            m.insert(QStringLiteral("category"), a.category);
            m.insert(QStringLiteral("appId"), a.appId);
            m.insert(QStringLiteral("appName"), a.name);
            m_rows.append(m);
        }
        emit tilesChanged();
        emit rowsChanged();
        emit dashboardSettingsChanged();
        m_configStamp = QFileInfo(userConfigPath()).lastModified();
        emit dockChanged();
        qInfo("carui: %d apps configured\n", g_apps.size());
    }

    Q_INVOKABLE QVariantList availableApps(bool showAll = false) const
    {
        QVariantList l;
        for (const AvailableApp &a : g_available) {
            const bool supported = a.sdk.valid || a.saildroid;
            if (!showAll && !supported) continue;
            QVariantMap m;
            m.insert(QStringLiteral("id"), a.id);
            m.insert(QStringLiteral("name"), a.name);
            m.insert(QStringLiteral("icon"), a.icon);
            m.insert(QStringLiteral("sdkIntegrated"), supported);
            QSettings desktop(QStringLiteral("/usr/share/applications/") + a.id + QStringLiteral(".desktop"), QSettings::IniFormat);
            m.insert(QStringLiteral("backgroundPlayer"), a.id == QLatin1String("jolla-mediaplayer")
                || a.sdk.mediaTemplate()
                || !desktop.value(QStringLiteral("Desktop Entry/X-Sailplay-BackgroundService")).toString().isEmpty());
            l.append(m);
        }
        return l;
    }

    Q_INVOKABLE void authorizeCommunicationApps()
    {
        if (!m_permissionApps.isEmpty()) return;
        m_permissionApps = QStringList{QStringLiteral("sailplay-phone-backend"), QStringLiteral("sailplay-messages-backend"),
            QStringLiteral("sailplay-phone"), QStringLiteral("sailplay-messages")};
        requestCommunicationPermission();
    }

    Q_INVOKABLE void addMapping(const QString &category, const QString &appId)
    {
        for (const QVariant &v : m_rows) {
            QVariantMap m = v.toMap();
            if (m.value("category").toString() == category
                && m.value("appId").toString() == appId)
                return;
        }
        QVariantMap m;
        m.insert(QStringLiteral("category"), category);
        m.insert(QStringLiteral("appId"), appId);
        const AvailableApp *a = findAvailable(appId);
        m.insert(QStringLiteral("appName"),
                 a ? a->name : appId);
        m_rows.append(m);
        emit rowsChanged();
    }

    Q_INVOKABLE void removeMapping(int index)
    {
        if (index < 0 || index >= m_rows.size())
            return;
        m_rows.removeAt(index);
        emit rowsChanged();
    }

    Q_INVOKABLE bool toggleApp(const QString &appId)
    {
        const AvailableApp *a = findAvailable(appId);
        if (!a || !a->carSupported()) return false;
        const QVariantList previousRows = m_rows;
        bool removed = false;
        for (int i = m_rows.size() - 1; i >= 0; --i) {
            if (m_rows.at(i).toMap().value(QStringLiteral("appId")).toString()
                    == appId) {
                m_rows.removeAt(i);
                removed = true;
            }
        }
        if (!removed) {
            QVariantMap m;
            m.insert(QStringLiteral("category"), QStringLiteral("其他"));
            m.insert(QStringLiteral("appId"), appId);
            m.insert(QStringLiteral("appName"), a->name);
            m_rows.append(m);
        }
        const bool saved = saveConfig();
        if (!saved) m_rows = previousRows;
        emit rowsChanged();
        return saved;
    }

    Q_INVOKABLE bool saveConfig()
    {
        QSaveFile f(userConfigPath());
        QDir().mkpath(QDir::home().filePath(QStringLiteral(".config/carlife")));
        if (!f.open(QIODevice::WriteOnly | QIODevice::Text))
            return false;
        f.write("# Sailplay SDK app selection\n");
        for (const QVariant &v : m_rows) {
            QVariantMap m = v.toMap();
            f.write(m.value("category").toString().toUtf8());
            f.write(":");
            f.write(m.value("appId").toString().toUtf8());
            f.write("\n");
        }
        if (!f.commit())
            return false;
        g_apps = readApps();
        for (const AppInfo &app : g_apps) {
            if (!g_recent.contains(app.appId)) g_recent.append(app.appId);
        }
        m_configStamp = QFileInfo(userConfigPath()).lastModified();
        emit tilesChanged();
        emit dockChanged();
        qInfo("carui: config saved, %d apps\n", g_apps.size());
        return true;
    }

    Q_INVOKABLE void tileClicked(int index)
    {
        const QVariantList visibleApps = tiles();
        if (index < 0 || index >= visibleApps.size())
            return;
        dockClicked(visibleApps.at(index).toMap().value(QStringLiteral("appId")).toString());
    }

    Q_INVOKABLE void dockClicked(const QString &appId)
    {
        const AvailableApp *a = findAvailable(appId);
        if (!a)
            return;
        activate(appId, a->exec, a->name);
    }

    Q_INVOKABLE void homeClicked()
    {
        if (!m_dashboardActive && (m_musicActive || !m_currentApp.isEmpty())) {
            if (m_returnToDashboard) {
                openDashboard();
                return;
            }
            if (!m_currentApp.isEmpty()) hideCurrent();
            else writeCmd(QStringLiteral("H"));
        } else if (!m_dashboardActive) {
            openDashboard();
            return;
        } else {
            writeCmd(QStringLiteral("H"));
        }
        m_dashboardActive = false;
        m_musicActive = false;
        m_navigation->setActive(false);
        m_returnToDashboard = false;
        saveShellView(QStringLiteral("apps"));
        emit currentAppChanged();
    }

public slots:
    Q_SCRIPTABLE void handlePhoneKey(const QString &action)
    {
        qInfo("carui: phone key action=%s\n", qPrintable(action));
        emit phoneKeyPressed(action);
    }

public:
    Q_INVOKABLE QString lookupContactName(const QString &number) const
    {
        if (number.trimmed().isEmpty()) return QString();
        QDBusMessage request = QDBusMessage::createMethodCall(
            QStringLiteral("org.sailplay.System.Phone"),
            QStringLiteral("/org/sailplay/System/Phone"),
            QStringLiteral("org.sailplay.System.Phone"),
            QStringLiteral("lookupContact"));
        request << number;
        const QDBusMessage reply = QDBusConnection::sessionBus().call(request, QDBus::Block, 500);
        if (reply.type() == QDBusMessage::ReplyMessage && !reply.arguments().isEmpty())
            return reply.arguments().first().toString();
        return QString();
    }

signals:
    void communicationPermissionsFinished(bool successful);
    void phoneKeyPressed(const QString &action);
    void playerLyricsAvailable(const QString &key, const QVariantList &rows, int offsetMs, const QString &plainText);
    void playerPlaybackFinished(const QString &service, bool success);
    void playerQueueAvailable(const QString &service, const QVariantList &items, int index, const QString &revision, bool loading, bool error);
    void playerPositionAvailable(const QString &service, const QString &trackKey, double seconds);
    void playerRatesAvailable(const QString &service, int requestId, double maximumRate, double rate);
    void themeSettingsChanged();
    void showMusicLyricsChanged();
    void rememberedMusicChanged();
    void musicAppRequested(const QString &appId);
    void dashboardSettingsChanged();
    void weatherSettingsChanged();
    void artworkAvailable(const QString &key, const QUrl &localUrl);
    void projectionSettingsChanged();
    void keyboardHeightPercentChanged();
    void nonTouchKeyForwardingChanged();
    void projectionProtocolChanged();
    void connectionSettingsOpenFailed();
    void tilesChanged();
    void rowsChanged();
    void dockChanged();
    void currentAppChanged();
    void serviceRunningChanged();
    void loggingEnabledChanged();
    void iosVersionChanged();
    void statusChanged();

private:
    static QString musicSettingsPath() {
        return QDir::homePath() + QStringLiteral("/.config/sailplay/music.ini");
    }
    void updateMusicSettings() {
        QSettings settings(musicSettingsPath(), QSettings::IniFormat);
        settings.sync();
        const bool show = settings.value(QStringLiteral("ShowLyrics"), true).toBool();
        if (settings.status() != QSettings::NoError || show == m_showMusicLyrics) return;
        m_showMusicLyrics = show;
        emit showMusicLyricsChanged();
    }
    bool m_showMusicLyrics = true;
    QStringList m_permissionApps;
    void requestCommunicationPermission()
    {
        if (m_permissionApps.isEmpty()) { emit communicationPermissionsFinished(true); return; }
        const QString app = m_permissionApps.first();
        QDBusMessage call = QDBusMessage::createMethodCall(QStringLiteral("org.sailfishos.sailjaild1"),
            QStringLiteral("/org/sailfishos/sailjaild1"), QStringLiteral("org.sailfishos.sailjaild1"),
            QStringLiteral("PromptLaunchPermissions"));
        call << app;
        auto *watcher = new QDBusPendingCallWatcher(QDBusConnection::systemBus().asyncCall(call, 120000), this);
        connect(watcher, &QDBusPendingCallWatcher::finished, this, [this, watcher, app]() {
            const QDBusPendingReply<QStringList> reply = *watcher;
            watcher->deleteLater();
            const QStringList required = app.endsWith(QStringLiteral("backend"))
                ? QStringList{QStringLiteral("Contacts"), QStringLiteral("CommunicationHistory"), QStringLiteral("Phone")} : QStringList();
            bool successful = !reply.isError();
            for (const QString &permission : required) successful = successful && reply.value().contains(permission);
            if (app == QStringLiteral("sailplay-messages-backend")) successful = successful && reply.value().contains(QStringLiteral("Messages"));
            if (!successful) { m_permissionApps.clear(); emit communicationPermissionsFinished(false); return; }
            m_permissionApps.removeFirst();
            requestCommunicationPermission();
        });
    }
    bool m_projection;
    SailplayNavigationHost *m_navigation;
    SailplayContentHost *m_content;
    SailplayMusicHost *m_music;
    QString musicApplicationId(const QString &id) const {
        if (findAvailable(id)) return id;
        QSettings legacy(QStringLiteral("/usr/share/applications/") + id + QStringLiteral(".desktop"), QSettings::IniFormat);
        const QString service = legacy.value(QStringLiteral("Desktop Entry/X-Sailplay-BackgroundService")).toString();
        if (service.isEmpty()) return QString();
        for (const AvailableApp &candidate : g_available) {
            QSettings desktop(QStringLiteral("/usr/share/applications/") + candidate.id + QStringLiteral(".desktop"), QSettings::IniFormat);
            if (desktop.value(QStringLiteral("Desktop Entry/X-Sailplay-BackgroundService")).toString() == service)
                return candidate.id;
        }
        return QString();
    }
    void attachMusicSession(const QString &id) {
        if (!m_projection) return;
        const AvailableApp *available = findAvailable(id);
        if (available) m_music->open(available->sdk);
    }
    QSet<QString> m_positionPending;
    QSet<QString> m_playPending;
    QSet<QString> m_queuePending;
    mutable QHash<QString, QString> m_queueProviders;
    QSet<QString> m_lyricsPending;
    QVariantMap m_status;
    void setStatus(const QString &key, const QVariant &value)
    {
        if (m_status.value(key) == value && m_status.contains(key)) return;
        m_status.insert(key, value);
        emit statusChanged();
    }
    void query(const QString &service, const QString &path, const QString &iface,
               const QString &method, const std::function<void(const QDBusMessage &)> &done,
               const QList<QVariant> &args = {})
    {
        QDBusMessage message = QDBusMessage::createMethodCall(service, path, iface, method);
        message.setArguments(args);
        auto *watcher = new QDBusPendingCallWatcher(QDBusConnection::systemBus().asyncCall(message, 3000), this);
        connect(watcher, &QDBusPendingCallWatcher::finished, this, [watcher, done]() {
            QDBusMessage reply = watcher->reply();
            if (reply.type() != QDBusMessage::ErrorMessage) done(reply);
            watcher->deleteLater();
        });
    }
    void updateStatus()
    {
        // Prefer kernel battery data; some devices have no Statefs/UPower battery.
        int level = -1;
        bool chargingKnown = false, isCharging = false;
        QStringList supplies;
        supplies << QStringLiteral("battery");
        const QDir power(QStringLiteral("/sys/class/power_supply"));
        for (const QString &name : power.entryList(QDir::Dirs | QDir::NoDotAndDotDot)) {
            if (name == "battery") continue;
            QFile type(power.filePath(name + "/type"));
            if (type.open(QIODevice::ReadOnly) && type.readAll().trimmed() == "Battery")
                supplies << name;
        }
        for (const QString &name : supplies) {
            QFile capacity(power.filePath(name + "/capacity"));
            bool ok = false;
            if (!capacity.open(QIODevice::ReadOnly)) continue;
            int value = capacity.readAll().trimmed().toInt(&ok);
            if (!ok || value < 0 || value > 100) continue;
            level = value;
            QFile state(power.filePath(name + "/status"));
            if (state.open(QIODevice::ReadOnly)) {
                const QByteArray value = state.readAll().trimmed();
                chargingKnown = value == "Charging" || value == "Discharging"
                    || value == "Full" || value == "Not charging";
                isCharging = value == "Charging";
            }
            break;
        }
        if (level < 0) {
            QFile battery(QStringLiteral("/run/state/namespaces/Battery/ChargePercentage"));
            if (battery.open(QIODevice::ReadOnly)) {
                bool ok = false;
                int value = battery.readAll().trimmed().toInt(&ok);
                if (ok && value >= 0 && value <= 100) level = value;
            }
        }
        if (!chargingKnown) {
            QFile charging(QStringLiteral("/run/state/namespaces/Battery/IsCharging"));
            if (charging.open(QIODevice::ReadOnly)) {
                const QByteArray value = charging.readAll().trimmed();
                chargingKnown = value == "1" || value == "0";
                isCharging = value == "1";
            }
        }
        setStatus("battery", level);
        setStatus("charging", chargingKnown && isCharging);
        if (level < 0 || !chargingKnown)
            query("org.freedesktop.UPower", "/org/freedesktop/UPower/devices/DisplayDevice",
                  "org.freedesktop.DBus.Properties", "GetAll", [this, level, chargingKnown](const QDBusMessage &r) {
                if (r.arguments().isEmpty()) return;
                QVariantMap p = qdbus_cast<QVariantMap>(r.arguments().first());
                if (!p.value("IsPresent").toBool()) return;
                if (level < 0 && p.contains("Percentage"))
                    setStatus("battery", qBound(0, qRound(p.value("Percentage").toDouble()), 100));
                if (!chargingKnown) setStatus("charging", p.value("State").toInt() == 1);
            }, {QStringLiteral("org.freedesktop.UPower.Device")});
        query("net.connman", "/", "net.connman.Manager", "GetServices", [this](const QDBusMessage &r) {
            if (r.arguments().isEmpty()) return;
            const QDBusArgument a = r.arguments().first().value<QDBusArgument>();
            bool connected = false;
            int strength = 0;
            a.beginArray();
            while (!a.atEnd()) {
                QDBusObjectPath path; QVariantMap p;
                a.beginStructure(); a >> path >> p; a.endStructure();
                QString state = p.value("State").toString();
                if (p.value("Type") == "wifi" && (state == "ready" || state == "online")) {
                    connected = true; strength = p.value("Strength").toInt();
                }
            }
            a.endArray();
            setStatus("wifiConnected", connected);
            setStatus("wifiStrength", strength);
        });
        QSettings ril(QStringLiteral("/etc/ofono/ril_subscription.conf"), QSettings::IniFormat);
        const bool mobileSupported = !ril.value(QStringLiteral("Settings/EmptyConfig"), false).toBool();
        setStatus("mobileSupported", mobileSupported);
        if (!mobileSupported) {
            setStatus("mobileStrength", -1);
            setStatus("mobileType", "");
            return;
        }
        query("org.ofono", "/", "org.ofono.Manager", "GetModems", [this](const QDBusMessage &r) {
            if (r.arguments().isEmpty()) return;
            const QDBusArgument a = r.arguments().first().value<QDBusArgument>();
            QString modem;
            a.beginArray();
            while (!a.atEnd()) {
                QDBusObjectPath path; QVariantMap p;
                a.beginStructure(); a >> path >> p; a.endStructure();
                if (p.value("Online").toBool()) modem = path.path();
            }
            a.endArray();
            if (modem.isEmpty()) { setStatus("mobileStrength", -1); setStatus("mobileType", ""); return; }
            query("org.ofono", modem, "org.ofono.NetworkRegistration", "GetProperties", [this](const QDBusMessage &reply) {
                if (reply.arguments().isEmpty()) return;
                QVariantMap p = qdbus_cast<QVariantMap>(reply.arguments().first());
                bool registered = p.value("Status") == "registered" || p.value("Status") == "roaming";
                setStatus("mobileStrength", registered ? p.value("Strength").toInt() : -1);
                QString tech = p.value("Technology").toString();
                setStatus("mobileType", tech == "lte" ? "4G" : tech == "nr" ? "5G" : tech == "umts" || tech == "hspa" || tech == "hspap" ? "3G" : registered ? "2G" : "");
            });
        });
    }
    QVariantList m_rows;
    QString m_currentApp;
    SailplayThemeSettings m_theme;
    bool m_dashboardActive = false;
    bool m_musicActive = false;
    bool m_returnToDashboard = false;
    QNetworkAccessManager *m_artworkNetwork = nullptr;
    QSet<QString> m_artworkPending;
    QMap<QString, qint64> m_appPids;
    QMap<QString, QProcess *> m_renderers;
    QDateTime m_dashboardStamp;
    QString m_dashboardMapSetting;
    QVariantList m_weatherLocations;
    QSet<QString> m_hiddenApps;
    QString m_lastHiddenApp;
    QDateTime m_configStamp;
    QDateTime m_displayStamp;
    QDateTime m_protocolStamp;
    QDateTime m_connectionStamp;
    bool m_serviceRunning = false;
    bool m_serviceBusy = false;
    bool m_loggingEnabled = false;
    QString m_serviceState = QStringLiteral("unknown");
    QString m_serviceError;
    QString m_musicError;
    bool m_serviceQueryPending = false;
    bool m_reconnectPending = false;
    bool m_reconnectQueryPending = false;

    void updateReconnectState()
    {
        if (!m_reconnectPending || m_reconnectQueryPending) return;
        m_reconnectQueryPending = true;
        QDBusMessage call = QDBusMessage::createMethodCall(
            QStringLiteral("org.freedesktop.systemd1"),
            QStringLiteral("/org/freedesktop/systemd1/unit/sailplay_2dreconnect_2eservice"),
            QStringLiteral("org.freedesktop.DBus.Properties"), QStringLiteral("Get"));
        call << QStringLiteral("org.freedesktop.systemd1.Unit") << QStringLiteral("ActiveState");
        auto *watcher = new QDBusPendingCallWatcher(QDBusConnection::systemBus().asyncCall(call), this);
        connect(watcher, &QDBusPendingCallWatcher::finished, this, [this, watcher]() {
            m_reconnectQueryPending = false;
            const QDBusMessage reply = watcher->reply();
            QString state;
            if (reply.type() != QDBusMessage::ErrorMessage && !reply.arguments().isEmpty())
                state = qvariant_cast<QDBusVariant>(reply.arguments().first()).variant().toString();
            if (state != QStringLiteral("activating")) {
                m_reconnectPending = false;
                m_serviceBusy = false;
                if (state == QStringLiteral("failed"))
                    m_serviceError = tr("Car connection request failed; see sailplay-reconnect service log.");
                else if (reply.type() == QDBusMessage::ErrorMessage)
                    m_serviceError = reply.errorMessage();
                emit serviceRunningChanged();
            }
            watcher->deleteLater();
        });
    }

    void updateServiceState()
    {
        if (m_serviceQueryPending) return;
        m_serviceQueryPending = true;
        QDBusMessage call = QDBusMessage::createMethodCall(
            QStringLiteral("org.freedesktop.systemd1"),
            QStringLiteral("/org/freedesktop/systemd1/unit/sailplay_2eservice"),
            QStringLiteral("org.freedesktop.DBus.Properties"),
            QStringLiteral("Get"));
        call << QStringLiteral("org.freedesktop.systemd1.Unit")
             << QStringLiteral("ActiveState");
        auto *watcher = new QDBusPendingCallWatcher(QDBusConnection::systemBus().asyncCall(call), this);
        connect(watcher, &QDBusPendingCallWatcher::finished, this, [this, watcher]() {
        m_serviceQueryPending = false;
        const QDBusMessage reply = watcher->reply();
        QString state = QStringLiteral("unknown");
        bool running = false;
        if (reply.type() != QDBusMessage::ErrorMessage && !reply.arguments().isEmpty()) {
            const QDBusVariant value = qvariant_cast<QDBusVariant>(
                reply.arguments().first());
            state = value.variant().toString();
            running = state == QLatin1String("active")
                   || state == QLatin1String("activating");
        }
        if (running != m_serviceRunning || state != m_serviceState) {
            m_serviceRunning = running;
            m_serviceState = state;
            emit serviceRunningChanged();
        }
        watcher->deleteLater();
        });
    }
    // CarPlay semantics: the tapped app replaces whatever is on screen; a
    // hidden app comes back instead of being launched twice (native apps
    // launched as bare binaries have no single-instance guard).
    void rememberShellOrigin() {
        if (m_dashboardActive) m_returnToDashboard = true;
        else if (!m_musicActive && m_currentApp.isEmpty()) m_returnToDashboard = false;
    }
    void openContent(const AvailableApp &app)
    {
        rememberShellOrigin();
        if (!m_currentApp.isEmpty()) hideCurrent();
        writeCmd(QStringLiteral("H"));
        m_navigation->setActive(false);
        m_dashboardActive = false;
        m_musicActive = false;
        m_content->setActive(true);
        m_content->open(app.sdk, app.name);
        m_currentApp = app.id;
        moveToFront(app.id);
        emit dockChanged();
        emit currentAppChanged();
    }
    void activate(const QString &appId, const QString &exec,
                  const QString &name)
    {
        const AvailableApp *available = findAvailable(appId);
        if (!available || !available->carSupported()) return;
        if (isMusicApp(appId) && !(available && available->sdk.renderer())
                && !(available && available->sdk.contentTemplate() && m_projection)) {
            ensureMusicBackend(appId);
            moveToFront(appId);
            openMusic();
            // The view keeps its selected player; tell it which one was asked for.
            emit musicAppRequested(musicApplicationId(appId));
            emit dockChanged();
            return;
        }
        rememberShellOrigin();
        if (available && available->sdk.contentTemplate() && !available->sdk.navigationTemplate() && m_projection) {
            if (isMusicApp(appId)) {
                ensureMusicBackend(appId);
                emit musicAppRequested(musicApplicationId(appId));
            }
            openContent(*available);
            return;
        }
        if (available && available->sdk.navigationTemplate() && m_projection) {
            if (!m_currentApp.isEmpty()) hideCurrent();
            writeCmd(QStringLiteral("H"));
            m_dashboardActive = false;
            m_musicActive = false;
            m_navigation->setActive(true);
            m_navigation->open(available->sdk, name);
            setDashboardApp(QStringLiteral("map"), appId);
            m_currentApp = appId;
            moveToFront(appId);
            emit dockChanged();
            emit currentAppChanged();
            return;
        }
        m_navigation->setActive(false);
        if (m_dashboardActive || m_musicActive) {
            writeCmd(QStringLiteral("H"));
            m_dashboardActive = false;
            m_musicActive = false;
        }
        if (appId == m_currentApp)
            return;   // already on screen
        if (m_hiddenApps.contains(appId)) {
            const bool restoreLast = m_currentApp.isEmpty()
                                     && appId == m_lastHiddenApp;
            // Switching between two already-running apps must hide the
            // current one before restoring the requested one. Otherwise the
            // compositor has two visible/input-capable content surfaces.
            if (!m_currentApp.isEmpty())
                hideCurrent();
            writeCmd(restoreLast ? QStringLiteral("S")
                                 : QStringLiteral("S ") + appKey(appId));
            m_currentApp = appId;
            m_hiddenApps.remove(appId);
            if (available->mapCapable())
                setDashboardApp(QStringLiteral("map"), appId);
            qInfo("carui: showing %s\n",
                    name.toUtf8().constData());
            emit currentAppChanged();
            return;
        }
        qInfo("carui: launching %s\n", name.toUtf8().constData());
        const qint64 pid = available ? launchProjectedApp(*available) : launchApp(appId, exec);
        if (pid <= 0) return;
        if (available->sdk.capabilities.contains(QStringLiteral("navigation")))
            setDashboardApp(QStringLiteral("map"), appId);
        m_appPids[appId] = pid;
        moveToFront(appId);
        if (!m_currentApp.isEmpty())
            hideCurrent();   // the new app replaces the one on screen
        m_currentApp = appId;
        emit dockChanged();
        emit currentAppChanged();
    }

    qint64 launchProjectedApp(const AvailableApp &app)
    {
        if (app.saildroid) {
            const QString launcher = QStringLiteral("/home/art/current/libexec/saildroid-app");
            if (!m_projection || app.saildroidPackage.isEmpty() || !QFileInfo(launcher).isExecutable())
                return 0;
            int screenW = 800, screenH = 480;
            if (QScreen *scr = QGuiApplication::primaryScreen()) {
                const QRect geo = scr->geometry();
                if (geo.width() > 0 && geo.height() > 0) {
                    screenW = geo.width();
                    screenH = geo.height();
                }
            }
            const int dockW = qRound(screenW / 9.0);
            const int contentW = qMax(320, screenW - dockW);
            const int contentH = qMax(240, screenH);
            const QString sizeArg = QStringLiteral("%1x%2").arg(contentW).arg(contentH);
            const QString densityArg = QString::number(contentH >= 720 ? 213 : 180);

            QProcess *process = new QProcess(this);
            QProcessEnvironment environment = QProcessEnvironment::systemEnvironment();
            environment.insert(QStringLiteral("WAYLAND_DISPLAY"), QStringLiteral("imira-comp-0"));
            environment.insert(QStringLiteral("SAILDROID_WAYLAND_DISPLAY"), QStringLiteral("imira-comp-0"));
            environment.insert(QStringLiteral("SAILDROID_PROJECTION"), QStringLiteral("1"));
            environment.insert(QStringLiteral("SAILDROID_USE_ZYGOTE"), QStringLiteral("0"));
            environment.insert(QStringLiteral("CARLIFE_APP_KEY"), appKey(app.id));
            process->setProcessEnvironment(environment);
            process->setProcessChannelMode(QProcess::ForwardedChannels);
            m_renderers.insert(app.id, process);
            connect(process, static_cast<void(QProcess::*)(int, QProcess::ExitStatus)>(&QProcess::finished),
                    this, [this, process, app](int code, QProcess::ExitStatus) {
                const qint64 pid = process->property("sailplayIdentityPid").toLongLong();
                QFile record(QStringLiteral("/run/user/100000/sailplay-app-%1").arg(pid));
                if (pid > 0 && record.open(QIODevice::ReadOnly)
                    && record.readAll() == process->property("sailplayIdentityBytes").toByteArray()) {
                    record.close();
                    record.remove();
                }
                if (m_renderers.value(app.id) != process) {
                    process->deleteLater();
                    return;
                }
                m_renderers.remove(app.id);
                m_appPids.remove(app.id);
                m_hiddenApps.remove(app.id);
                if (m_currentApp == app.id) { m_currentApp.clear(); emit currentAppChanged(); }
                qInfo("carui: saildroid %s exited code=%d\n", qPrintable(app.saildroidPackage), code);
                process->deleteLater();
            });
            connect(QCoreApplication::instance(), &QCoreApplication::aboutToQuit, process, [process, app, launcher]() {
                QProcess::execute(launcher, QStringList() << QStringLiteral("--package") << app.saildroidPackage << QStringLiteral("--close"));
                if (!process->waitForFinished(1500)) {
                    process->terminate();
                    if (!process->waitForFinished(1000)) { process->kill(); process->waitForFinished(500); }
                }
            });
            QStringList args;
            args << QStringLiteral("--package") << app.saildroidPackage
                 << QStringLiteral("--wayland-display") << QStringLiteral("imira-comp-0")
                 << QStringLiteral("--display-size") << sizeArg
                 << QStringLiteral("--display-density") << densityArg;
            process->start(launcher, args);
            if (!process->waitForStarted(1500)) {
                m_renderers.remove(app.id);
                qInfo("carui: saildroid %s failed: %s\n", qPrintable(app.saildroidPackage), qPrintable(process->errorString()));
                process->deleteLater();
                return 0;
            }
            const qint64 pid = process->processId();
            const QByteArray identity = publishAppIdentity(pid, app.id, false);
            process->setProperty("sailplayIdentityPid", pid);
            process->setProperty("sailplayIdentityBytes", identity);
            qInfo("carui: saildroid %s launched pid=%lld size=%s\n",
                  qPrintable(app.saildroidPackage), static_cast<long long>(pid), qPrintable(sizeArg));
            return pid;
        }
        if (!app.sdk.renderer()) return launchApp(app.id, app.exec);
        if (!m_projection || !QFileInfo(app.sdk.rendererExecutable).isExecutable()) return 0;
        QProcess *process = new QProcess(this);
        QProcessEnvironment environment = QProcessEnvironment::systemEnvironment();
        environment.insert(QStringLiteral("QT_QPA_PLATFORM"), QStringLiteral("wayland"));
        environment.insert(QStringLiteral("WAYLAND_DISPLAY"), QStringLiteral("imira-comp-0"));
        environment.insert(QStringLiteral("QT_IM_MODULE"), QStringLiteral("none"));
        environment.insert(QStringLiteral("CARLIFE_APP_KEY"), appKey(app.id));
        environment.insert(QStringLiteral("SAILPLAY_RENDERER_SERVICE"), app.sdk.service);
        environment.insert(QStringLiteral("SAILPLAY_RENDERER_PATH"), app.sdk.path);
        process->setProcessEnvironment(environment);
        process->setProcessChannelMode(QProcess::ForwardedChannels);
        QTimer *identityTimer = new QTimer(process);
        identityTimer->setInterval(100);
        connect(identityTimer, &QTimer::timeout, process, [process, identityTimer, app]() {
            // Firejail's root supervisor hides its proc children file from
            // the launcher. Public stat parent IDs still identify this tree.
            const int attempts = identityTimer->property("attempts").toInt() + 1;
            identityTimer->setProperty("attempts", attempts);
            if (attempts > 150 || process->state() == QProcess::NotRunning) { identityTimer->stop(); return; }
            const qint64 pid = rendererProcessId(process->processId(),
                identityTimer->property("supervisorStart").toByteArray(), app.sdk.rendererExecutable);
            if (pid <= 0) return;
            const QByteArray identity = publishAppIdentity(pid, app.id, true);
            if (identity.isEmpty()) return;
            identityTimer->setProperty("identityPid", pid);
            identityTimer->setProperty("identityBytes", identity);
            identityTimer->stop();
            qInfo("carui: renderer %s client pid=%lld\n", qPrintable(app.id), static_cast<long long>(pid));
        });
        m_renderers.insert(app.id, process);
        connect(process, static_cast<void(QProcess::*)(int, QProcess::ExitStatus)>(&QProcess::finished),
                this, [this, process, identityTimer, app](int code, QProcess::ExitStatus) {
            identityTimer->stop();
            const qint64 pid = identityTimer->property("identityPid").toLongLong();
            QFile record(QStringLiteral("/run/user/100000/sailplay-app-%1").arg(pid));
            if (pid > 0 && record.open(QIODevice::ReadOnly)
                && record.readAll() == identityTimer->property("identityBytes").toByteArray()) {
                record.close();
                record.remove();
            }
            if (m_renderers.value(app.id) != process) {
                process->deleteLater();
                return;
            }
            m_renderers.remove(app.id);
            m_appPids.remove(app.id);
            m_hiddenApps.remove(app.id);
            if (m_currentApp == app.id) { m_currentApp.clear(); emit currentAppChanged(); }
            qInfo("carui: renderer %s exited code=%d\n", qPrintable(app.id), code);
            process->deleteLater();
        });
        connect(QCoreApplication::instance(), &QCoreApplication::aboutToQuit, process, [process]() {
            process->closeWriteChannel();
            if (!process->waitForFinished(1500)) {
                process->terminate();
                if (!process->waitForFinished(1500)) { process->kill(); process->waitForFinished(1000); }
            }
        });
        process->start(QStringLiteral("/usr/bin/sailjail"), QStringList() << QStringLiteral("-p")
            << app.sdk.rendererDesktopId << QStringLiteral("--") << app.sdk.rendererExecutable);
        if (!process->waitForStarted(1000)) {
            m_renderers.remove(app.id);
            qInfo("carui: renderer %s failed: %s\n", qPrintable(app.id), qPrintable(process->errorString()));
            process->deleteLater();
            return 0;
        }
        identityTimer->setProperty("supervisorStart", processFields(process->processId()).value(19));
        identityTimer->start();
        return process->processId();
    }

    void writeCmd(const QString &cmd)
    {
        QByteArray runtime = qgetenv("XDG_RUNTIME_DIR");
        if (runtime.isEmpty())
            runtime = QByteArray("/run/user/") + QByteArray::number(static_cast<qulonglong>(::geteuid()));
        const QByteArray path = runtime + "/imira-touch";
        const int fd = ::open(path.constData(), O_WRONLY | O_NONBLOCK | O_NOFOLLOW);
        if (fd < 0)
            return;
        struct stat st;
        if (::fstat(fd, &st) == 0 && S_ISFIFO(st.st_mode) && st.st_uid == ::geteuid()) {
            const QByteArray payload = cmd.toUtf8() + '\n';
            const ssize_t ignored = ::write(fd, payload.constData(), size_t(payload.size()));
            Q_UNUSED(ignored);
        }
        ::close(fd);
    }

    // H <name>: hide the app on screen (named so the compositor can tell
    // stacked hidden apps apart)
    void hideCurrent()
    {
        writeCmd(QStringLiteral("H"));
        if (navigationActive()) {
            m_navigation->setActive(false);
            m_currentApp.clear();
            return;
        }
        if (contentActive()) {
            m_content->setActive(false);
            m_currentApp.clear();
            return;
        }
        m_hiddenApps.insert(m_currentApp);
        m_lastHiddenApp = m_currentApp;
        m_currentApp.clear();
    }
};

static void inheritSystemLocale()
{
    if (!qgetenv("LANG").isEmpty())
        return;
    QFile f(QStringLiteral("/etc/locale.conf"));
    if (!f.open(QIODevice::ReadOnly | QIODevice::Text))
        return;
    while (!f.atEnd()) {
        const QByteArray line = f.readLine().trimmed();
        if (line.startsWith("LANG=")) {
            const QByteArray locale = line.mid(5);
            qputenv("LANG", locale);
            qputenv("LC_MESSAGES", locale);
            break;
        }
    }
}

Q_DECL_EXPORT int main(int argc, char **argv)
{
    const bool mobileSettings = argc > 1
        && QString::fromLocal8Bit(argv[1]).endsWith(QStringLiteral("mobile-settings.qml"));
    if (mobileSettings) installMobileDiagnostics();
    qmlRegisterType<SailplayMapCanvas>("Sailplay", 1, 0, "MapCanvas");
    ::signal(SIGPIPE, SIG_IGN);
    inheritSystemLocale();
    QGuiApplication app(argc, argv);
    SailplayInputDismissal inputDismissal;
    if (!mobileSettings) app.installEventFilter(&inputDismissal);
    QTranslator uiTranslator;
    QString uiLocale = QString::fromUtf8(qgetenv("LC_ALL"));
    if (uiLocale.isEmpty()) uiLocale = QString::fromUtf8(qgetenv("LC_MESSAGES"));
    if (uiLocale.isEmpty()) uiLocale = QLocale::system().name();
    uiLocale.remove(QRegExp(QStringLiteral("[.@].*$")));
    if (uiLocale.startsWith(QStringLiteral("zh"))) {
        uiLocale = (uiLocale.contains(QStringLiteral("TW")) || uiLocale.contains(QStringLiteral("HK"))
                    || uiLocale.contains(QStringLiteral("Hant"))) ? QStringLiteral("zh_TW") : QStringLiteral("zh_CN");
    }
    if (uiTranslator.load(QLocale(uiLocale), QStringLiteral("sailplay"), QStringLiteral("_"),
                          QStringLiteral("/opt/sailplay/carui/translations")))
        app.installTranslator(&uiTranslator);
    app.setApplicationName(mobileSettings ? QStringLiteral("harbour-sailplay")
                                          : QStringLiteral("carlife-ui"));
    // Use the same engine setup as native Sailfish applications, including
    // image://theme providers required by the lock-screen media buttons.
    QQuickView *themeView = SailfishApp::createView();
    QQmlEngine &engine = *themeView->engine();

    CarUiController controller(nullptr, !mobileSettings);
    QTimer shutdownTimer;
    if (!mobileSettings) {
        QDBusConnection::sessionBus().registerService(QStringLiteral("com.sailplay.CarUI"));
        QDBusConnection::sessionBus().registerObject(QStringLiteral("/com/sailplay/CarUI"),
            &controller, QDBusConnection::ExportScriptableSlots);
        ::signal(SIGTERM, requestUiStop);
        ::signal(SIGINT, requestUiStop);
        QObject::connect(&shutdownTimer, &QTimer::timeout, &app, [&app]() {
            if (g_stopRequested) app.quit();
        });
        shutdownTimer.start(100);
    }
    QObject::connect(&app, &QCoreApplication::aboutToQuit, &controller, [&controller]() {
        controller.closeSessions();
    });
    engine.rootContext()->setContextProperty("carController", &controller);
    loadRecent();
    controller.reloadConfig();

    const char *qml = argc > 1 ? argv[1] : "/opt/sailplay/carui/main.qml";
    if (mobileSettings) {
        QQuickView *view = SailfishApp::createView();
        view->rootContext()->setContextProperty("carController", &controller);
        view->setSource(QUrl::fromLocalFile(QString::fromLocal8Bit(qml)));
        if (view->status() == QQuickView::Error) {
            for (const auto &e : view->errors())
                qInfo("QML error: %s\n",
                        e.toString().toUtf8().constData());
            delete view;
            return 1;
        }
        view->show();
        qInfo("carui: showing mobile settings %s\n", qml);
        const int result = app.exec();
        delete view;
        return result;
    }

    QQmlComponent comp(&engine, QUrl::fromLocalFile(qml));
    if (comp.isError()) {
        for (const auto &e : comp.errors())
            qInfo("QML error: %s\n", e.toString().toUtf8().constData());
        return 1;
    }
    QObject *rootObj = comp.create();
    if (!rootObj) {
        qInfo("carui: component create failed\n");
        return 1;
    }
    QQuickWindow *win = qobject_cast<QQuickWindow *>(rootObj);
    if (!win && !mobileSettings) {
        qInfo("carui: no window\n");
        return 1;
    }

    qInfo("carui: loaded %s\n", qml);
    return app.exec();
}

#include "main.moc"
