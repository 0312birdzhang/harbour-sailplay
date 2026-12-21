import QtQuick 2.0
import Sailfish.Silica 1.0

ApplicationWindow {
    id: app
    function chooseThemeTime(daytime, notice) {
        var parts = (daytime ? carController.dayStart : carController.nightStart).split(":")
        var dialog = pageStack.push("Sailfish.Silica.TimePickerDialog", {hour: Number(parts[0]), minute: Number(parts[1])})
        dialog.accepted.connect(function() {
            var time = (dialog.hour < 10 ? "0" : "") + dialog.hour + ":" + (dialog.minute < 10 ? "0" : "") + dialog.minute
            if (!carController.setThemeTime(daytime, time))
                notice.text = qsTranslate("Sailplay", "Choose different day and night times")
        })
    }
    function serviceStateText(state) {
        var labels = { active: qsTranslate("Sailplay", "Running"),
                       inactive: qsTranslate("Sailplay", "Stopped"),
                       activating: qsTranslate("Sailplay", "Starting"),
                       deactivating: qsTranslate("Sailplay", "Stopping"),
                       failed: qsTranslate("Sailplay", "Failed"),
                       unknown: qsTranslate("Sailplay", "Unavailable") }
        return labels[state] || state
    }
    function projectionStateText() {
        var states = { connecting: qsTranslate("Sailplay", "Connecting"),
                       projecting: qsTranslate("Sailplay", "Projecting"),
                       restoring: qsTranslate("Sailplay", "Restoring Wi-Fi"),
                       idle: qsTranslate("Sailplay", "Waiting for car") }
        var state = states[carController.projectionConnectionState] || carController.projectionConnectionState
        return carController.activeProjectionProtocol ? carController.activeProjectionProtocol + " — " + state
                                                      : qsTranslate("Sailplay", "Waiting for car")
    }
    allowedOrientations: Orientation.All
    Component {
        id: connectionGuide
        ConnectionGuide {
            projectionStatusText: app.projectionStateText()
        }
    }
    cover: Component {
        CoverBackground {
            id: coverPage

            Image {
                anchors {
                    right: parent.right
                    bottom: parent.bottom
                    rightMargin: -width * 0.18
                    bottomMargin: Theme.paddingLarge * 2
                }
                width: parent.width * 0.78
                height: width
                fillMode: Image.PreserveAspectFit
                source: "file:///opt/sailplay/carui/harbour-sailplay.png"
                opacity: 0.14
            }

            Column {
                anchors {
                    top: parent.top
                    left: parent.left
                    right: parent.right
                    topMargin: Theme.paddingLarge
                    leftMargin: Theme.paddingLarge
                    rightMargin: Theme.paddingLarge
                }
                spacing: Theme.paddingSmall

                Label {
                    width: parent.width
                    text: "Sailplay"
                    color: Theme.highlightColor
                    font.pixelSize: Theme.fontSizeLarge
                    font.family: Theme.fontFamilyHeading
                    truncationMode: TruncationMode.Fade
                }

                Label {
                    width: parent.width
                    text: app.serviceStateText(carController.serviceState)
                    color: carController.serviceRunning ? Theme.primaryColor : Theme.secondaryColor
                    font.pixelSize: Theme.fontSizeSmall
                    truncationMode: TruncationMode.Fade
                }

                Label {
                    width: parent.width
                    text: app.projectionStateText()
                    color: carController.projectionConnectionState === "projecting"
                           ? Theme.highlightColor
                           : Theme.secondaryColor
                    font.pixelSize: Theme.fontSizeExtraSmall
                    wrapMode: Text.WordWrap
                    maximumLineCount: 2
                    truncationMode: TruncationMode.Fade
                }
            }

            CoverActionList {
                id: coverActionList
                enabled: !carController.serviceBusy

                CoverAction {
                    iconSource: "image://theme/icon-cover-refresh"
                    onTriggered: carController.connectCar()
                }

                CoverAction {
                    iconSource: carController.serviceRunning
                                ? "image://theme/icon-cover-pause"
                                : "image://theme/icon-cover-play"
                    onTriggered: carController.setServiceRunning(!carController.serviceRunning)
                }
            }
        }
    }
    initialPage: Component {
        Page {
            id: page
            allowedOrientations: Orientation.All
            property bool initialGuideHandled: false

            function openConnectionGuide() {
                initialGuideDelay.stop()
                pageStack.push(connectionGuide)
            }

            onStatusChanged: {
                if (status !== PageStatus.Active || initialGuideHandled) return
                initialGuideHandled = true
                if (!carController.connectionGuideCompleted()) initialGuideDelay.start()
            }

            Timer {
                id: initialGuideDelay
                interval: 1
                onTriggered: {
                    if (page.status === PageStatus.Active && carController.projectionConnectionState === "idle")
                        page.openConnectionGuide()
                }
            }

            SilicaFlickable {
                anchors.fill: parent
                contentHeight: content.height
                PullDownMenu {
                    MenuItem {
                        objectName: "resetAudioMenuItem"
                        text: qsTranslate("Sailplay", "Reset audio stream")
                        enabled: carController.projectionConnectionState === "projecting"
                        onClicked: carController.resetAudioStream()
                    }
                    MenuItem {
                        objectName: "aboutMenuItem"
                        text: qsTranslate("Sailplay", "About")
                        onClicked: pageStack.push(Qt.resolvedUrl("AboutPage.qml"))
                    }
                    MenuItem {
                        objectName: "connectionGuideMenuItem"
                        text: qsTranslate("Sailplay", "Connection guide")
                        onClicked: page.openConnectionGuide()
                    }
                }
                Column {
                    id: content
                    width: page.width
                    PageHeader { title: "Sailplay" }
                    SectionHeader { text: qsTranslate("Sailplay", "Projection service") }
                    TextSwitch {
                        text: qsTranslate("Sailplay", "Enable Sailplay")
                        description: qsTranslate("Sailplay", "Service status: %1").arg(app.serviceStateText(carController.serviceState))
                        automaticCheck: false
                        checked: carController.serviceRunning
                        enabled: !carController.serviceBusy
                        onClicked: carController.setServiceRunning(!checked)
                    }
                    ProjectionProtocolPicker {}
                    Label {
                        x: Theme.horizontalPageMargin
                        width: parent.width - 2 * Theme.horizontalPageMargin
                        wrapMode: Text.WordWrap
                        font.pixelSize: Theme.fontSizeSmall
                        color: Theme.secondaryColor
                        text: qsTranslate("Sailplay", "Automatic prefers CarPlay when a car offers both protocols. Reconnect after changing the protocol.")
                    }
                    Label {
                        x: Theme.horizontalPageMargin
                        width: parent.width - 2 * Theme.horizontalPageMargin
                        wrapMode: Text.WordWrap
                        color: Theme.highlightColor
                        text: app.projectionStateText()
                    }
                    Button {
                        anchors.horizontalCenter: parent.horizontalCenter
                        text: carController.serviceBusy ? qsTranslate("Sailplay", "Processing…")
                              : qsTranslate("Sailplay", "Connect / reconnect to car")
                        enabled: !carController.serviceBusy
                        onClicked: carController.connectCar()
                    }
                    Label {
                        x: Theme.horizontalPageMargin
                        width: parent.width - 2 * Theme.horizontalPageMargin
                        visible: text.length > 0
                        wrapMode: Text.WordWrap
                        color: Theme.highlightColor
                        text: carController.serviceError
                    }
                    SectionHeader { text: qsTranslate("Sailplay", "Car display theme") }
                    ComboBox {
                        id: themeModeComboBox
                        objectName: "themeModeComboBox"
                        label: qsTranslate("Sailplay", "Theme mode")
                        currentIndex: carController.themeMode
                        automaticSelection: false
                        menu: ContextMenu {
                            MenuItem { text: qsTranslate("Sailplay", "Headlight linked"); onClicked: carController.setThemeMode(0) }
                            MenuItem { text: qsTranslate("Sailplay", "Follow phone ambience"); onClicked: carController.setThemeMode(1) }
                            MenuItem { text: qsTranslate("Sailplay", "Custom"); onClicked: carController.setThemeMode(2) }
                        }
                    }
                    Connections {
                        target: carController
                        onThemeSettingsChanged: themeModeComboBox.currentIndex = carController.themeMode
                    }
                    Label {
                        x: Theme.horizontalPageMargin; width: parent.width - 2 * Theme.horizontalPageMargin
                        wrapMode: Text.WordWrap; font.pixelSize: Theme.fontSizeSmall; color: Theme.secondaryColor
                        text: qsTranslate("Sailplay", "Uses the car's day/night signal. Phone ambience is used until the car reports its state.")
                        visible: carController.themeMode === 0
                    }
                    ValueButton {
                        objectName: "dayThemeTimeButton"
                        label: qsTranslate("Sailplay", "Day theme starts")
                        visible: carController.themeMode === 2
                        value: carController.dayStart
                        onClicked: app.chooseThemeTime(true, saveNotice)
                    }
                    ValueButton {
                        objectName: "nightThemeTimeButton"
                        label: qsTranslate("Sailplay", "Night theme starts")
                        visible: carController.themeMode === 2
                        value: carController.nightStart
                        onClicked: app.chooseThemeTime(false, saveNotice)
                    }
                    Label {
                        x: Theme.horizontalPageMargin; width: parent.width - 2 * Theme.horizontalPageMargin
                        wrapMode: Text.WordWrap; font.pixelSize: Theme.fontSizeSmall; color: Theme.secondaryColor
                        text: qsTranslate("Sailplay", "Switches automatically using phone local time. Changes apply immediately to the car display.")
                        visible: carController.themeMode === 2
                    }
                    SectionHeader { text: qsTranslate("Sailplay", "Dashboard") }
                    ValueButton {
                        objectName: "dashboardWeatherButton"
                        label: qsTranslate("Sailplay", "Dashboard weather")
                        value: carController.dashboardWeather.city || (carController.dashboardWeatherLocation
                            ? qsTranslate("Sailplay", "Weather location unavailable") : qsTranslate("Sailplay", "Not set"))
                        onClicked: pageStack.push(Qt.resolvedUrl("WeatherLocationPage.qml"))
                    }
                    Label {
                        x: Theme.horizontalPageMargin
                        width: parent.width - 2 * Theme.horizontalPageMargin
                        wrapMode: Text.WordWrap
                        font.pixelSize: Theme.fontSizeSmall
                        color: Theme.secondaryColor
                        text: qsTranslate("Sailplay", "SDK maps are detected automatically. The last map used on the car display opens next time.")
                    }
                    SectionHeader { text: qsTranslate("Sailplay", "Music") }
                    TextSwitch {
                        objectName: "musicLyricsSwitch"
                        property bool saveFailed: false
                        text: qsTranslate("Sailplay", "Show lyrics")
                        description: saveFailed ? qsTranslate("Sailplay", "Save failed") : ""
                        automaticCheck: false
                        checked: carController.showMusicLyrics
                        onClicked: saveFailed = !carController.setShowMusicLyrics(!checked)
                    }
                    Label {
                        x: Theme.horizontalPageMargin; width: parent.width - 2 * Theme.horizontalPageMargin
                        wrapMode: Text.WordWrap; font.pixelSize: Theme.fontSizeSmall; color: Theme.secondaryColor
                        text: qsTranslate("Sailplay", "The music app stays on the phone; both screens control the same playback.")
                    }
                    SectionHeader { text: qsTranslate("Sailplay", "Car display home apps") }
                    ValueButton {
                        objectName: "appSelectionButton"
                        label: qsTranslate("Sailplay", "Manage displayed apps")
                        value: carController.selectedApps.length.toString()
                        onClicked: pageStack.push(Qt.resolvedUrl("AppSelectionPage.qml"))
                    }
                    SectionHeader { text: qsTranslate("Sailplay", "Car display") }
                    ComboBox {
                        label: qsTranslate("Sailplay", "Resolution")
                        visible: carController.projectionResolutions.length > 0
                        currentIndex: carController.resolutionIndex
                        menu: ContextMenu {
                            MenuItem { text: carController.projectionResolutions[0] || ""; onClicked: carController.setProjectionSettings(0, carController.projectionFps) }
                            MenuItem { text: carController.projectionResolutions[1] || ""; onClicked: carController.setProjectionSettings(1, carController.projectionFps) }
                            MenuItem { text: carController.projectionResolutions[2] || ""; onClicked: carController.setProjectionSettings(2, carController.projectionFps) }
                        }
                    }
                    Slider {
                        id: keyboardSizeSlider
                        objectName: "keyboardSizeSlider"
                        width: parent.width
                        label: qsTranslate("Sailplay", "Car keyboard size")
                        minimumValue: 25
                        maximumValue: 80
                        stepSize: 5
                        value: carController.keyboardHeightPercent
                        valueText: value === 40
                                   ? qsTranslate("Sailplay", "%1 % (default)").arg(value)
                                   : qsTranslate("Sailplay", "%1 %").arg(value)
                        onReleased: carController.setKeyboardHeightPercent(value)
                        Connections {
                            target: carController
                            onKeyboardHeightPercentChanged: keyboardSizeSlider.value = carController.keyboardHeightPercent
                        }
                    }
                    ComboBox {
                        label: qsTranslate("Sailplay", "Frame rate")
                        currentIndex: carController.projectionFps === 60 ? 1 : 0
                        menu: ContextMenu {
                            MenuItem { text: qsTranslate("Sailplay", "%1 fps").arg(Math.min(30, carController.maximumFps)); onClicked: carController.setProjectionSettings(carController.resolutionIndex, 30) }
                            MenuItem { text: qsTranslate("Sailplay", "%1 fps").arg(60); visible: carController.maximumFps >= 60; onClicked: carController.setProjectionSettings(carController.resolutionIndex, 60) }
                        }
                    }
                    Label {
                        x: Theme.horizontalPageMargin
                        width: parent.width - 2 * Theme.horizontalPageMargin
                        wrapMode: Text.WordWrap
                        font.pixelSize: Theme.fontSizeSmall
                        color: Theme.secondaryColor
                        text: carController.projectionResolutions.length > 0
                              ? qsTranslate("Sailplay", "Car display: %1; maximum %2 fps. Lower resolutions reduce encoding load. Reconnect to apply.")
                                .arg(carController.projectionResolutions[0]).arg(carController.maximumFps)
                              : qsTranslate("Sailplay", "Connect once to read the car display resolution and frame-rate limit.")
                    }
                    Label {
                        id: saveNotice
                        x: Theme.horizontalPageMargin
                        width: parent.width - 2 * Theme.horizontalPageMargin
                        horizontalAlignment: Text.AlignHCenter
                        color: Theme.highlightColor
                    }
                    Item { width: 1; height: Theme.paddingLarge }
                }
                VerticalScrollDecorator { }
            }
        }
    }
}
