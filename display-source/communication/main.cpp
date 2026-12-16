#include "backend.h"
#include "contenthost.h"
#include "sailplayrenderer.h"
#include "sailplaycontent.h"
#include "themesettings.h"
#include <QCoreApplication>
#include <QGuiApplication>
#include <QQmlComponent>
#include <QQmlContext>
#include <QQmlEngine>
#include <QQuickView>
#include <QTranslator>
#include <QLocale>
#include <QTimer>
#include <sailfishapp.h>
#include <cstdio>
#include <csignal>

namespace {
void translation(QTranslator &translator, QCoreApplication &app)
{
    if (translator.load(QLocale(), QStringLiteral("sailplay"), QStringLiteral("_"),
                        QStringLiteral("/opt/sailplay/carui/translations"))) app.installTranslator(&translator);
}

QObject *load(QQmlEngine &engine, const QString &filename)
{
    QQmlComponent component(&engine, QUrl::fromLocalFile(QStringLiteral("/opt/sailplay/communication/") + filename));
    QObject *object = component.create();
    if (!object) {
        for (const QQmlError &error : component.errors()) fprintf(stderr, "%s\n", qPrintable(error.toString()));
    }
    return object;
}
}

int main(int argc, char **argv)
{
    signal(SIGPIPE, SIG_IGN);
    const bool backendMode = argc == 3 && QByteArray(argv[1]) == QByteArray("--backend");
    if (backendMode) {
        const QString kind = QString::fromLocal8Bit(argv[2]);
        if (kind != QStringLiteral("phone") && kind != QStringLiteral("messages")) return 2;
        qputenv("QT_QPA_PLATFORM", "minimal");
        qputenv("QT_IM_MODULE", "none");
        QGuiApplication app(argc, argv);
        app.setQuitOnLastWindowClosed(false);
        app.setOrganizationName(QStringLiteral("org.sailplay"));
        app.setApplicationName(QStringLiteral("System") + kind);
        QTranslator translator;
        translation(translator, app);
        QQmlEngine engine;
        QObject *models = load(engine, QStringLiteral("models.qml"));
        if (!models) return 1;
        models->setParent(&engine);
        CommunicationBackend backend(kind, models);
        if (!backend.start()) return 1;
        return app.exec();
    }
    const QString service = QString::fromUtf8(qgetenv("SAILPLAY_RENDERER_SERVICE"));
    const bool phone = service == QStringLiteral("org.sailplay.System.Phone");
    if (!phone && service != QStringLiteral("org.sailplay.System.Messages")) return 2;
    qputenv("QT_IM_MODULE", "Maliit");
    qputenv("MALIIT_SERVER_ADDRESS", "unix:path=/run/user/100000/sailplay-maliit/socket");
    QGuiApplication app(argc, argv);
    app.setOrganizationName(QStringLiteral("org.sailplay"));
    app.setApplicationName(phone ? QStringLiteral("PhoneRenderer") : QStringLiteral("MessagesRenderer"));
    QTranslator translator;
    translation(translator, app);
    SailplayRenderer renderer;
    SailplayContentHost browser;
    SailplayApplication declaration;
    declaration.valid = true;
    declaration.applicationId = phone ? QStringLiteral("sailplay-phone") : QStringLiteral("sailplay-messages");
    declaration.desktopId = declaration.applicationId;
    declaration.service = service;
    declaration.path = QStringLiteral("/org/sailplay/v1/App");
    declaration.presentation = QStringLiteral("template");
    declaration.capabilities << QStringLiteral("content");
    browser.open(declaration, QCoreApplication::translate("Sailplay", phone ? "Phone" : "Messages"));
    QObject::connect(&renderer, &SailplayRenderer::activeChanged, &browser, [&]() { browser.setActive(renderer.active()); });
    QObject::connect(&renderer, &SailplayRenderer::closed, &app, &QCoreApplication::quit);
    QObject::connect(&app, &QCoreApplication::aboutToQuit, &browser, &SailplayContentHost::close);
    if (!renderer.start()) return 1;
    QQuickView *themeView = SailfishApp::createView();
    QQmlEngine &engine = *themeView->engine();
    engine.rootContext()->setContextProperty(QStringLiteral("renderer"), &renderer);
    engine.rootContext()->setContextProperty(QStringLiteral("browser"), &browser);
    engine.rootContext()->setContextProperty(QStringLiteral("phoneApp"), phone);
    SailplayThemeSettings theme;
    theme.update();
    engine.rootContext()->setContextProperty(QStringLiteral("dayTheme"), theme.dayTheme());
    engine.rootContext()->setContextProperty(QStringLiteral("followAmbience"), theme.followAmbience());
    const auto computeDisplayScale = []() -> double {
        QSettings caps(QStringLiteral("/run/sailplay-display.ini"), QSettings::IniFormat);
        caps.sync();
        const int w = caps.value(QStringLiteral("Display/width"), 1920).toInt();
        const int h = caps.value(QStringLiteral("Display/height"), 720).toInt();
        const int physW = qMax(0, caps.value(QStringLiteral("Display/widthPhysical"), 0).toInt());
        const int physH = qMax(0, caps.value(QStringLiteral("Display/heightPhysical"), 0).toInt());
        if (w < 320 || h < 240) return 1.0;
        const bool portrait = h > w;
        const bool hasPhys = physW >= 50 && physH >= 50;
        const double ppi = hasPhys
            ? qMin(double(w) / (double(physW) / 25.4), double(h) / (double(physH) / 25.4))
            : 0.0;
        const double fallback = portrait
            ? qMin(double(w) / 720.0, double(h) / 960.0)
            : qMin(double(w) / 960.0, double(h) / 720.0);
        const double maxLogical = portrait
            ? qMin(double(w) / 720.0, double(h) / 960.0)
            : qMin(double(w) / 960.0, double(h) / 720.0);
        return qMax(0.55, qMin(qMin(hasPhys ? (ppi / 160.0) : fallback, maxLogical), 2.0));
    };
    engine.rootContext()->setContextProperty(QStringLiteral("displayScale"), computeDisplayScale());
    QTimer themeTimer;
    QObject::connect(&themeTimer, &QTimer::timeout, &engine, [&]() {
        if (theme.update()) {
            engine.rootContext()->setContextProperty(QStringLiteral("dayTheme"), theme.dayTheme());
            engine.rootContext()->setContextProperty(QStringLiteral("followAmbience"), theme.followAmbience());
        }
    });
    themeTimer.start(1000);
    const auto updateState = [&]() {
        engine.rootContext()->setContextProperty(QStringLiteral("communicationState"), SailplayContent::decode(renderer.state()));
    };
    updateState();
    QObject::connect(&renderer, &SailplayRenderer::stateChanged, &engine, updateState);
    QObject *window = load(engine, QStringLiteral("Communication.qml"));
    if (!window) { delete themeView; return 1; }
    const int result = app.exec();
    delete window;
    delete themeView;
    return result;
}
