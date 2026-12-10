import QtQuick 2.0
import Sailfish.Silica 1.0

Page {
    id: aboutPage
    objectName: "sailplayAboutPage"
    allowedOrientations: Orientation.All
    property int diagnosticTapCount: 0
    readonly property bool diagnosticsUnlocked: carController.loggingEnabled || diagnosticTapCount >= 10
    function diagnosticTap() {
        diagnosticTapCount = Math.min(10, diagnosticTapCount + 1)
    }
    RemorsePopup { id: loggingRemorse }
    SilicaFlickable {
        anchors.fill: parent
        contentHeight: content.height
        Column {
            id: content
            width: aboutPage.width
            spacing: Theme.paddingMedium
            PageHeader { title: qsTranslate("Sailplay", "About") }
            Image {
                objectName: "sailplayAboutIcon"
                anchors.horizontalCenter: parent.horizontalCenter
                width: Theme.itemSizeExtraLarge; height: width
                source: "file:///opt/sailplay/carui/harbour-sailplay.png"
                fillMode: Image.PreserveAspectFit
                MouseArea {
                    objectName: "sailplayAboutIconTap"
                    anchors.fill: parent
                    onClicked: aboutPage.diagnosticTap()
                }
            }
            Label {
                objectName: "sailplayAboutName"
                anchors.horizontalCenter: parent.horizontalCenter
                text: "Sailplay"
                font.pixelSize: Theme.fontSizeExtraLarge
                color: Theme.highlightColor
                MouseArea {
                    objectName: "sailplayAboutNameTap"
                    anchors.fill: parent
                    onClicked: aboutPage.diagnosticTap()
                }
            }
            Label {
                objectName: "sailplayVersion"
                x: Theme.horizontalPageMargin; width: parent.width - 2 * x
                horizontalAlignment: Text.AlignHCenter
                text: qsTranslate("Sailplay", "Version %1").arg(carController.packageVersion)
                font.pixelSize: Theme.fontSizeSmall
                color: Theme.secondaryColor
            }
            ComboBox {
                id: iosVersionComboBox
                objectName: "sailplayIosVersionComboBox"
                visible: aboutPage.diagnosticsUnlocked
                width: parent.width
                label: qsTranslate("Sailplay", "CarPlay iOS compatibility")
                currentIndex: carController.iosVersionIndex
                function selectVersion(index) {
                    aboutPage.diagnosticTapCount = 10
                    diagnosticError.text = carController.setIosVersion(index) ? ""
                        : qsTranslate("Sailplay", "Could not save iOS compatibility setting")
                    currentIndex = carController.iosVersionIndex
                }
                menu: ContextMenu {
                    MenuItem { text: "iOS 9"; onClicked: iosVersionComboBox.selectVersion(0) }
                    MenuItem { text: "iOS 17"; onClicked: iosVersionComboBox.selectVersion(1) }
                    MenuItem { text: qsTranslate("Sailplay", "iOS 27 (experimental)"); onClicked: iosVersionComboBox.selectVersion(2) }
                }
                Connections {
                    target: carController
                    onIosVersionChanged: iosVersionComboBox.currentIndex = carController.iosVersionIndex
                }
            }
            Label {
                visible: aboutPage.diagnosticsUnlocked
                x: Theme.horizontalPageMargin; width: parent.width - 2 * x
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontSizeSmall
                color: Theme.secondaryColor
                text: qsTranslate("Sailplay", "Reconnect to apply. iOS 27 uses the experimental build identity 24A1.")
            }
            TextSwitch {
                objectName: "sailplayLoggingSwitch"
                visible: aboutPage.diagnosticsUnlocked
                width: parent.width
                text: qsTranslate("Sailplay", "Collect diagnostic logs")
                description: qsTranslate("Sailplay", "Save detailed connection logs privately and rotate them automatically. The setting takes effect during the current session.")
                automaticCheck: false
                checked: carController.loggingEnabled
                onClicked: {
                    if (checked) {
                        loggingRemorse.execute(qsTranslate("Sailplay", "Disabling diagnostic logs"), function() {
                            if (carController.setLoggingEnabled(false)) {
                                diagnosticError.text = ""
                                aboutPage.diagnosticTapCount = 0
                            } else {
                                diagnosticError.text = qsTranslate("Sailplay", "Could not save diagnostic logging setting")
                            }
                        })
                    } else {
                        loggingRemorse.cancel()
                        aboutPage.diagnosticTapCount = 10
                        diagnosticError.text = carController.setLoggingEnabled(true) ? ""
                            : qsTranslate("Sailplay", "Could not save diagnostic logging setting")
                    }
                }
            }
            Label {
                objectName: "sailplayLoggingPathHint"
                visible: aboutPage.diagnosticsUnlocked
                x: Theme.horizontalPageMargin; width: parent.width - 2 * x
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontSizeSmall
                color: Theme.secondaryColor
                text: qsTranslate("Sailplay", "Logs are saved in %1").arg("/var/lib/sailplay/logs")
            }
            Label {
                id: diagnosticError
                visible: aboutPage.diagnosticsUnlocked && text.length > 0
                x: Theme.horizontalPageMargin; width: parent.width - 2 * x
                wrapMode: Text.WordWrap
                color: Theme.errorColor
                font.pixelSize: Theme.fontSizeSmall
            }
            Label {
                x: Theme.horizontalPageMargin; width: parent.width - 2 * x
                wrapMode: Text.WordWrap
                text: qsTranslate("Sailplay", "Wireless CarPlay for SailfishOS. Projects a dedicated car interface over Bluetooth and Wi-Fi, with touch input, app launching and a map, weather and music dashboard.")
            }
            Button {
                anchors.horizontalCenter: parent.horizontalCenter
                text: qsTranslate("Sailplay", "Source code")
                onClicked: Qt.openUrlExternally("https://github.com/0312birdzhang/harbour-sailplay")
            }
            Label {
                x: Theme.horizontalPageMargin; width: parent.width - 2 * x
                wrapMode: Text.WordWrap
                text: qsTranslate("Sailplay", "License: %1").arg("GPL-3.0-or-later")
                font.pixelSize: Theme.fontSizeSmall
                color: Theme.secondaryColor
            }
            SectionHeader { text: qsTranslate("Sailplay", "Acknowledgements") }
            Label {
                x: Theme.horizontalPageMargin; width: parent.width - 2 * x
                wrapMode: Text.WordWrap
                text: qsTranslate("Sailplay", "Thanks to the projects that made Sailplay possible. Upstream components retain their respective licenses and copyright notices.")
                font.pixelSize: Theme.fontSizeSmall
            }
            Repeater {
                objectName: "sailplayAcknowledgements"
                model: [
                    { name: "Sailife", url: "https://github.com/0312birdzhang/harbour-sailife", detail: qsTranslate("Sailplay", "Car launcher and projection pipeline") },
                    { name: "Imira", url: "https://github.com/JimKnopfIoT/harbour-imira", detail: qsTranslate("Sailplay", "Virtual display, capture and audio latency") },
                    { name: "sailfish-weather", url: "https://github.com/sailfishos/sailfish-weather", detail: qsTranslate("Sailplay", "Weather components and Events view reference") },
                    { name: "zzmusic", url: "https://github.com/ZeroX-S/zzmusic", detail: qsTranslate("Sailplay", "Music artwork handling") },
                    { name: "Sailfish Connect", url: "https://github.com/R1tschY/harbour-sailfishconnect", detail: qsTranslate("Sailplay", "SailfishOS system integration reference") },
                    { name: "DiPlay", url: "https://github.com/shihabal3amri/DiPlay", detail: qsTranslate("Sailplay", "CarPlay receiver and interoperability testing") },
                    { name: "mib2q-carplay-rgi", url: "https://github.com/luka-dev/mib2q-carplay-rgi", detail: qsTranslate("Sailplay", "Instrument navigation, lane guidance and CarPlay view-area reference") },
                    { name: "CarDeck", url: "https://github.com/shaonialife/cardeck", detail: "Wireless CarPlay protocol notes and multi-vehicle compatibility reference" },
                    { name: "Qt", url: "https://www.qt.io/", detail: qsTranslate("Sailplay", "Application UI and music controls") },
                    { name: "Sailfish Silica", url: "https://docs.sailfishos.org/Reference/Silica/", detail: qsTranslate("Sailplay", "Application UI and music controls") },
                    { name: "Amber.Mpris", url: "https://github.com/sailfishos/amber-mpris", detail: qsTranslate("Sailplay", "Application UI and music controls") },
                    { name: "x264", url: "https://www.videolan.org/developers/x264.html", detail: qsTranslate("Sailplay", "H.264 video encoding") },
                    { name: "FFmpeg", url: "https://ffmpeg.org/", detail: qsTranslate("Sailplay", "AAC audio encoding") },
                    { name: "PulseAudio", url: "https://www.freedesktop.org/wiki/Software/PulseAudio/", detail: qsTranslate("Sailplay", "Audio routing and monitor capture") },
                    { name: "BlueZ", url: "https://www.bluez.org/", detail: qsTranslate("Sailplay", "Bluetooth and Wi-Fi integration") },
                    { name: "ConnMan", url: "https://git.kernel.org/pub/scm/network/connman/connman.git/", detail: qsTranslate("Sailplay", "Bluetooth and Wi-Fi integration") },
                    { name: "OpenSSL", url: "https://www.openssl.org/", detail: qsTranslate("Sailplay", "Cryptography and development tests") },
                    { name: "cryptography", url: "https://cryptography.io/", detail: qsTranslate("Sailplay", "Cryptography and development tests") }
                ]
                delegate: Column {
                    x: Theme.horizontalPageMargin
                    width: content.width - 2 * x
                    spacing: Theme.paddingSmall
                    Label {
                        width: parent.width
                        textFormat: Text.StyledText
                        font.pixelSize: Theme.fontSizeExtraSmall
                        wrapMode: Text.WordWrap
                        linkColor: Theme.highlightColor
                        font.letterSpacing: 2;
                        text: "<a href=\"" + modelData.url + "\">" + modelData.name + "</a>"
                        onLinkActivated: Qt.openUrlExternally(link)
                    }

                    Label {
                        width: parent.width
                        text: modelData.detail
                        wrapMode: Text.WordWrap
                        font.pixelSize: Theme.fontSizeSmall
                        color: Theme.secondaryColor
                    }
                    Item { width: 1; height: Theme.paddingSmall }
                }
            }
            Item { width: 1; height: Theme.paddingLarge }
        }
        VerticalScrollDecorator { }
    }
}
