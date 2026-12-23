#ifndef SAILPLAY_APPSUPPORTICON_H
#define SAILPLAY_APPSUPPORTICON_H

#include <QDir>
#include <QRegularExpression>
#include <QSettings>
#include <QString>
#include <QStringList>

// Android App Support reports an MPRIS DesktopEntry of the form
// "<package with dots as underscores>-" (for example "it_fast4x_riplay-").
// Its launcher lives in ~/.local/share/applications as
// "apkd_launcher_<that DesktopEntry><activity>.desktop", whose Icon= is an
// absolute PNG path. Launchers are taken in sorted order; one without Icon=
// is skipped for the next of the same package. Returns that Icon= value, or nothing when the entry is
// not of this form or no launcher matches. The entry is matched as a literal
// file name prefix, never used as a glob.
static inline QString appSupportLauncherIcon(const QString &desktopEntry,
                                             const QString &applicationsDir)
{
    static const QRegularExpression form(
        QStringLiteral("^[A-Za-z0-9_.]+-$"));
    if (!form.match(desktopEntry).hasMatch())
        return QString();
    const QString prefix = QStringLiteral("apkd_launcher_") + desktopEntry;
    QDir dir(applicationsDir);
    QStringList files = dir.entryList(QStringList() << QStringLiteral("apkd_launcher_*.desktop"),
                                      QDir::Files, QDir::Name);
    files.sort();
    for (const QString &fn : files) {
        if (!fn.startsWith(prefix))
            continue;
        QSettings desktop(dir.filePath(fn), QSettings::IniFormat);
        const QString icon = desktop.value(QStringLiteral("Desktop Entry/Icon")).toString();
        if (!icon.isEmpty())
            return icon;
    }
    return QString();
}

#endif
