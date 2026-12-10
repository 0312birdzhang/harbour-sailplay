import QtQuick 2.0
import Sailfish.Silica 1.0

Page {
    id: guide
    objectName: "sailplayConnectionGuide"
    allowedOrientations: Orientation.All

    property string projectionStatusText
    property int step: 0
    property bool settingsOpenFailed: false
    property bool saveFailed: false
    property bool connectionRequested: false
    readonly property bool landscape: width > height
    readonly property bool projecting: carController.projectionConnectionState === "projecting"
    readonly property bool lastStep: step === steps.length - 1
    readonly property bool canFinish: projecting || connectionRequested
    readonly property var steps: [
        {
            title: qsTranslate("Sailplay", "Disclaimer"),
            description: qsTranslate("Sailplay", "Sailplay is an independent project provided as is. Compatibility and stability vary by phone and car."),
            image: ""
        },
        {
            title: qsTranslate("Sailplay", "Prepare your car"),
            description: qsTranslate("Sailplay", "Enable wireless CarPlay or wireless Android Auto on the car display and open its menu for adding a phone. Choose the projection protocol below."),
            image: Qt.resolvedUrl("harbour-sailplay.png")
        },
        {
            title: qsTranslate("Sailplay", "Pair with your car"),
            description: qsTranslate("Sailplay", "Turn on Bluetooth on both devices and pair the phone with the car. Confirm that the pairing codes match. If the car is already paired, keep Bluetooth on and continue."),
            image: "image://theme/icon-m-bluetooth?" + Theme.highlightColor
        },
        {
            title: qsTranslate("Sailplay", "Turn on Wi-Fi"),
            description: qsTranslate("Sailplay", "Enable Wi-Fi on the phone and keep Bluetooth on. Sailplay receives the network details over Bluetooth and joins the car’s Wi-Fi automatically."),
            image: "image://theme/icon-m-wlan?" + Theme.highlightColor
        },
        {
            title: qsTranslate("Sailplay", "Connect to the car"),
            description: qsTranslate("Sailplay", "Tap Connect to start the connection and enable Finish. Select this phone on the car display if prompted."),
            image: Qt.resolvedUrl("harbour-sailplay.png")
        }
    ]

    onStepChanged: {
        flickable.contentY = 0
        settingsOpenFailed = false
        saveFailed = false
    }

    Connections {
        target: carController
        onConnectionSettingsOpenFailed: guide.settingsOpenFailed = true
    }

    SilicaFlickable {
        id: flickable
        anchors { top: parent.top; left: parent.left; right: parent.right; bottom: navigation.top }
        contentHeight: content.height
        clip: true

        PullDownMenu {
            MenuItem {
                objectName: "connectionGuideSkip"
                text: qsTranslate("Sailplay", "Skip for now")
                onClicked: pageStack.pop()
            }
        }

        Column {
            id: content
            width: flickable.width
            spacing: guide.landscape ? Theme.paddingMedium : Theme.paddingLarge

            PageHeader { title: qsTranslate("Sailplay", "Connection guide") }

            Label {
                x: Theme.horizontalPageMargin
                width: parent.width - 2 * x
                text: qsTranslate("Sailplay", "Step %1 of %2").arg(guide.step + 1).arg(guide.steps.length)
                color: Theme.secondaryColor
                font.pixelSize: Theme.fontSizeSmall
            }

            Row {
                x: Theme.horizontalPageMargin
                width: parent.width - 2 * x
                spacing: Theme.paddingSmall

                Repeater {
                    model: guide.steps.length
                    Rectangle {
                        width: (parent.width - (guide.steps.length - 1) * parent.spacing) / guide.steps.length
                        height: Theme.paddingSmall
                        radius: height / 2
                        color: index <= guide.step ? Theme.highlightColor : Theme.secondaryColor
                        opacity: index <= guide.step ? 1 : 0.25
                    }
                }
            }

            Image {
                anchors.horizontalCenter: parent.horizontalCenter
                visible: !guide.landscape && guide.step > 0
                width: Math.min(parent.width / 3, Theme.iconSizeExtraLarge * 1.5)
                height: width
                fillMode: Image.PreserveAspectFit
                source: visible ? guide.steps[guide.step].image : ""
            }

            Label {
                objectName: "connectionGuideTitle"
                x: Theme.horizontalPageMargin
                width: parent.width - 2 * x
                text: guide.steps[guide.step].title
                color: Theme.highlightColor
                font.pixelSize: Theme.fontSizeLarge
                wrapMode: Text.WordWrap
            }

            Label {
                x: Theme.horizontalPageMargin
                width: parent.width - 2 * x
                text: guide.steps[guide.step].description
                wrapMode: Text.WordWrap
            }

            Label {
                x: Theme.horizontalPageMargin
                width: parent.width - 2 * x
                visible: guide.step === 0
                text: qsTranslate("Sailplay", "Set up and troubleshoot projection only while parked. While driving, keep your attention on the road and follow local traffic laws.")
                wrapMode: Text.WordWrap
            }

            Label {
                objectName: "connectionGuideTrademarkNotice"
                x: Theme.horizontalPageMargin
                width: parent.width - 2 * x
                visible: guide.step === 0
                text: qsTranslate("Sailplay", "Apple CarPlay is a trademark of Apple Inc. Android Auto is a trademark of Google LLC.")
                color: Theme.secondaryColor
                font.pixelSize: Theme.fontSizeSmall
                wrapMode: Text.WordWrap
            }

            ProjectionProtocolPicker {
                objectName: "connectionGuideProtocol"
                width: parent.width
                visible: guide.step === 1
            }

            Button {
                objectName: "connectionGuideSettings"
                anchors.horizontalCenter: parent.horizontalCenter
                visible: guide.step === 2 || guide.step === 3
                text: guide.step === 2 ? qsTranslate("Sailplay", "Open Bluetooth settings")
                                       : qsTranslate("Sailplay", "Open Wi-Fi settings")
                onClicked: {
                    guide.settingsOpenFailed = false
                    carController.openConnectionSettings(guide.step === 2)
                }
            }

            Label {
                x: Theme.horizontalPageMargin
                width: parent.width - 2 * x
                visible: (guide.step === 2 || guide.step === 3) && guide.settingsOpenFailed
                text: qsTranslate("Sailplay", "Could not open system settings. Open the settings page manually to continue.")
                wrapMode: Text.WordWrap
                color: Theme.highlightColor
            }

            Label {
                objectName: "connectionGuideStatus"
                x: Theme.horizontalPageMargin
                width: parent.width - 2 * x
                visible: guide.lastStep
                text: guide.projectionStatusText
                wrapMode: Text.WordWrap
                color: guide.projecting ? Theme.highlightColor : Theme.secondaryColor
            }

            Button {
                objectName: "connectionGuideConnect"
                anchors.horizontalCenter: parent.horizontalCenter
                visible: guide.lastStep && !guide.projecting
                enabled: !carController.serviceBusy
                text: carController.serviceBusy ? qsTranslate("Sailplay", "Processing…") : qsTranslate("Sailplay", "Connect")
                onClicked: {
                    guide.connectionRequested = true
                    carController.connectCar()
                }
            }

            Label {
                x: Theme.horizontalPageMargin
                width: parent.width - 2 * x
                visible: (guide.step === 1 || guide.lastStep) && text.length > 0
                text: carController.serviceError
                wrapMode: Text.WordWrap
                color: Theme.highlightColor
            }

            Item { width: 1; height: Theme.paddingSmall }
        }

        VerticalScrollDecorator {}
    }

    Column {
        id: navigation
        anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
        spacing: Theme.paddingMedium

        Label {
            x: Theme.horizontalPageMargin
            width: parent.width - 2 * x
            visible: guide.saveFailed
            text: qsTranslate("Sailplay", "Save failed")
            wrapMode: Text.WordWrap
            color: Theme.highlightColor
        }

        Row {
            anchors.horizontalCenter: parent.horizontalCenter
            width: Math.min(parent.width - 2 * Theme.horizontalPageMargin, 2 * Theme.buttonWidthLarge + spacing)
            spacing: Theme.paddingMedium

            Button {
                objectName: "connectionGuidePrevious"
                visible: guide.step > 0
                width: (parent.width - parent.spacing) / 2
                text: qsTranslate("Sailplay", "Previous")
                onClicked: guide.step--
            }

            Button {
                objectName: "connectionGuideNext"
                width: guide.step === 0 ? parent.width : (parent.width - parent.spacing) / 2
                text: guide.step === 0 ? qsTranslate("Sailplay", "Agree and continue")
                      : guide.lastStep ? qsTranslate("Sailplay", "Finish") : qsTranslate("Sailplay", "Continue")
                enabled: !guide.lastStep || guide.canFinish
                onClicked: {
                    if (!guide.lastStep) {
                        guide.step++
                    } else if (guide.canFinish) {
                        guide.saveFailed = !carController.completeConnectionGuide()
                        if (!guide.saveFailed) pageStack.pop()
                    }
                }
            }
        }

        Item { width: 1; height: Theme.paddingMedium }
    }
}
