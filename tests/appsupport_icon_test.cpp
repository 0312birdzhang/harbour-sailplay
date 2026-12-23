// Unit test for appSupportLauncherIcon() (display-source/carui/appsupporticon.h).
// Build: qmake tests/appsupport_icon_test.pro && make && ./sailplay-appsupport-icon-test
// On a phone: ./sailplay-appsupport-icon-test <DesktopEntry> <applications dir>
// prints the icon the car UI would take for that MPRIS DesktopEntry.
#include "../display-source/carui/appsupporticon.h"

#include <QFile>
#include <QTemporaryDir>
#include <QTextStream>
#include <cstdio>

static int failures = 0;

static void check(bool ok, const char *what)
{
    std::printf("%s %s\n", ok ? "PASS" : "FAIL", what);
    if (!ok)
        ++failures;
}

static void launcher(const QString &dir, const QString &name, const QString &icon)
{
    QFile f(dir + QStringLiteral("/") + name);
    f.open(QIODevice::WriteOnly | QIODevice::Truncate);
    QTextStream out(&f);
    out << "[Desktop Entry]\nType=Application\nName=Test\n";
    if (!icon.isNull())
        out << "Icon=" << icon << "\n";
    out << "Exec=apkd-launcher -i defaultuser test.apk test/test.Main\n";
}

int main(int argc, char **argv)
{
    if (argc == 3) {
        const QString icon = appSupportLauncherIcon(QString::fromLocal8Bit(argv[1]),
                                                    QString::fromLocal8Bit(argv[2]));
        std::printf("%s\n", qPrintable(icon));
        return icon.isEmpty() ? 1 : 0;
    }
    QTemporaryDir tmp;
    const QString d = tmp.path();
    launcher(d, QStringLiteral("apkd_launcher_it_fast4x_riplay-it_fast4x_riplay_MainActivity.desktop"),
             QStringLiteral("/icons/riplay.png"));
    launcher(d, QStringLiteral("apkd_launcher_com_aspiro_tidal-com_aspiro_wamp_TidalActivity.desktop"),
             QStringLiteral("/icons/tidal.png"));
    launcher(d, QStringLiteral("apkd_launcher_com_aspiro_tidal-com_aspiro_wamp_A.desktop"),
             QStringLiteral("/icons/tidal-a.png"));
    // A longer package sharing the first characters must not match a shorter one.
    launcher(d, QStringLiteral("apkd_launcher_org_example_app_pro-org_example_Main.desktop"),
             QStringLiteral("/icons/pro.png"));
    launcher(d, QStringLiteral("apkd_launcher_org_noicon-org_noicon_Main.desktop"), QString());
    // The first launcher of a package has no Icon=: the next one's icon is taken.
    launcher(d, QStringLiteral("apkd_launcher_org_split-org_split_A.desktop"), QString());
    launcher(d, QStringLiteral("apkd_launcher_org_split-org_split_B.desktop"), QStringLiteral("/icons/split-b.png"));
    launcher(d, QStringLiteral("it_fast4x_riplay-.desktop"), QStringLiteral("/icons/wrong.png"));

    check(appSupportLauncherIcon(QStringLiteral("it_fast4x_riplay-"), d)
              == QLatin1String("/icons/riplay.png"), "App Support entry resolves to its launcher icon");
    check(appSupportLauncherIcon(QStringLiteral("com_aspiro_tidal-"), d)
              == QLatin1String("/icons/tidal-a.png"), "several launchers: the first in sorted order wins");
    check(appSupportLauncherIcon(QStringLiteral("org_example_app-"), d).isEmpty(),
          "a longer package with the same start does not match");
    check(appSupportLauncherIcon(QStringLiteral("org_noicon-"), d).isEmpty(),
          "a launcher without Icon= gives nothing");
    check(appSupportLauncherIcon(QStringLiteral("org_split-"), d) == QLatin1String("/icons/split-b.png"),
          "a launcher without Icon= is skipped for the next one of the package");
    check(appSupportLauncherIcon(QStringLiteral("org_missing-"), d).isEmpty(),
          "no launcher gives nothing");
    check(appSupportLauncherIcon(QStringLiteral("jolla-mediaplayer"), d).isEmpty(),
          "an ordinary desktop id does not take this path");
    check(appSupportLauncherIcon(QStringLiteral("it_fast4x_riplay"), d).isEmpty(),
          "an entry without the trailing dash does not take this path");
    check(appSupportLauncherIcon(QStringLiteral("*-"), d).isEmpty(), "a wildcard is refused");
    check(appSupportLauncherIcon(QStringLiteral("it_fast4x_*-"), d).isEmpty(), "a partial wildcard is refused");
    check(appSupportLauncherIcon(QStringLiteral("../it_fast4x_riplay-"), d).isEmpty(), "a path is refused");
    check(appSupportLauncherIcon(QStringLiteral(""), d).isEmpty(), "an empty entry gives nothing");
    check(appSupportLauncherIcon(QStringLiteral("it_fast4x_riplay-"), d + QStringLiteral("/none")).isEmpty(),
          "a missing directory gives nothing");

    std::printf("%s: %d failure(s)\n", failures ? "FAILED" : "OK", failures);
    return failures ? 1 : 0;
}
