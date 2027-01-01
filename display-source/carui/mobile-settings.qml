import QtQuick 2.0
import Sailfish.Silica 1.0

ApplicationWindow {
    id: app
    function chooseThemeTime(daytime, notice) {
        var parts = (daytime ? carController.dayStart : carController.nightStart).split(":")
        var dialog = pageStack.push("Sailfish.Silica.TimePickerDialog", {hour: Number(parts[0]), minute: Number(parts[1])})
        dialog.accepted.connect(function() {
            var time = (dialog.hour < 10 ? "0" : "") + dialog.hour + ":" + (dialog.minute < 10 ? "0" : "") + dialog.minute
            if (!carController.setThemeTime(daytime, time) && notice)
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
    function formatDuration(seconds) {
        if (!seconds || seconds < 0) return "00:00"
        var h = Math.floor(seconds / 3600)
        var m = Math.floor((seconds % 3600) / 60)
        var s = Math.floor(seconds % 60)
        var mm = (m < 10 ? "0" : "") + m
        var ss = (s < 10 ? "0" : "") + s
        return h > 0 ? (h + ":" + mm + ":" + ss) : (mm + ":" + ss)
    }

    allowedOrientations: Orientation.All

    Component {
        id: connectionGuide
        ConnectionGuide {
            projectionStatusText: app.projectionStateText()
        }
    }

    Component {
        id: headUnitProfilePickerPage
        Page {
            allowedOrientations: Orientation.All
            SilicaListView {
                anchors.fill: parent
                model: carController.headUnitProfiles
                header: PageHeader {
                    title: qsTranslate("Sailplay", "Choose head unit profile")
                }
                delegate: BackgroundItem {
                    width: parent.width
                    height: Math.max(Theme.iconSizeLarge + Theme.paddingLarge, itemCol.height + 2 * Theme.paddingMedium)
                    readonly property bool isSelected: modelData.id === carController.selectedHeadUnitProfileId

                    Row {
                        x: Theme.horizontalPageMargin
                        width: parent.width - 2 * Theme.horizontalPageMargin
                        anchors.verticalCenter: parent.verticalCenter
                        spacing: Theme.paddingMedium

                        Image {
                            width: Theme.iconSizeMedium
                            height: Theme.iconSizeMedium
                            anchors.verticalCenter: parent.verticalCenter
                            fillMode: Image.PreserveAspectFit
                            smooth: true
                            source: modelData.icon ? Qt.resolvedUrl(modelData.icon) : ""
                        }

                        Column {
                            id: itemCol
                            width: parent.width - Theme.iconSizeMedium - Theme.paddingMedium
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: Theme.paddingSmall / 2

                            Row {
                                width: parent.width
                                spacing: Theme.paddingSmall
                                Label {
                                    width: parent.width - (isSelected ? Theme.iconSizeSmall + Theme.paddingSmall : 0)
                                    text: modelData.label ? qsTranslate("Sailplay", modelData.label) : ""
                                    color: isSelected ? Theme.highlightColor : Theme.primaryColor
                                    font.bold: isSelected
                                    truncationMode: TruncationMode.Fade
                                }
                                Label {
                                    visible: isSelected
                                    text: "✓"
                                    color: Theme.highlightColor
                                    font.bold: true
                                }
                            }
                            Label {
                                width: parent.width
                                text: modelData.model ? qsTranslate("Sailplay", modelData.model) : ""
                                color: isSelected ? Theme.secondaryHighlightColor : Theme.secondaryColor
                                font.pixelSize: Theme.fontSizeExtraSmall
                                truncationMode: TruncationMode.Fade
                            }
                            Label {
                                visible: !!(modelData.notes && modelData.notes.length > 0)
                                width: parent.width
                                text: modelData.notes ? qsTranslate("Sailplay", modelData.notes) : ""
                                color: Theme.secondaryColor
                                font.pixelSize: Theme.fontSizeExtraSmall
                                wrapMode: Text.WordWrap
                            }
                        }
                    }

                    onClicked: {
                        carController.setHeadUnitProfile(modelData.id)
                        pageStack.pop()
                    }
                }
                VerticalScrollDecorator {}
            }
        }
    }

    Component {
        id: myCarPage
        Page {
            allowedOrientations: Orientation.All
            SilicaFlickable {
                anchors.fill: parent
                contentHeight: col.height + Theme.paddingLarge
                Column {
                    id: col
                    width: parent.width
                    PageHeader { title: qsTranslate("Sailplay", "My head unit") }

                    SectionHeader { text: qsTranslate("Sailplay", "Head unit profile") }
                    ValueButton {
                        label: qsTranslate("Sailplay", "Head unit profile")
                        value: (carController.selectedHeadUnitProfile && carController.selectedHeadUnitProfile.label)
                               ? qsTranslate("Sailplay", carController.selectedHeadUnitProfile.label)
                               : qsTranslate("Sailplay", "Generic")
                        description: (carController.selectedHeadUnitProfile && carController.selectedHeadUnitProfile.model)
                                     ? qsTranslate("Sailplay", carController.selectedHeadUnitProfile.model)
                                     : ""
                        onClicked: pageStack.push(headUnitProfilePickerPage)
                    }
                    Label {
                        visible: !!(carController.selectedHeadUnitProfile && carController.selectedHeadUnitProfile.pairingHint)
                        x: Theme.horizontalPageMargin
                        width: parent.width - 2 * Theme.horizontalPageMargin
                        wrapMode: Text.WordWrap
                        font.pixelSize: Theme.fontSizeSmall
                        color: Theme.secondaryColor
                        text: carController.selectedHeadUnitProfile.pairingHint
                              ? qsTranslate("Sailplay", carController.selectedHeadUnitProfile.pairingHint)
                              : ""
                    }

                    SectionHeader { text: qsTranslate("Sailplay", "Current connection") }
                    DetailItem {
                        label: qsTranslate("Sailplay", "Head unit")
                        value: (carController.projectionSession && carController.projectionSession.deviceName)
                               ? carController.projectionSession.deviceName
                               : qsTranslate("Sailplay", "Not connected")
                    }
                    DetailItem {
                        label: qsTranslate("Sailplay", "Status")
                        value: app.projectionStateText()
                    }
                    DetailItem {
                        visible: !!(carController.projectionSession && carController.projectionSession.declaredDisplay)
                        label: qsTranslate("Sailplay", "Car display")
                        value: carController.projectionSession.declaredDisplay || ""
                    }

                    SectionHeader { text: qsTranslate("Sailplay", "Projection protocol") }
                    ProjectionProtocolPicker {}
                    Label {
                        x: Theme.horizontalPageMargin
                        width: parent.width - 2 * Theme.horizontalPageMargin
                        wrapMode: Text.WordWrap
                        font.pixelSize: Theme.fontSizeSmall
                        color: Theme.secondaryColor
                        text: qsTranslate("Sailplay", "Automatic prefers CarPlay when a car offers both protocols. Reconnect after changing the protocol.")
                    }

                    SectionHeader { text: qsTranslate("Sailplay", "Saved head units") }
                    Label {
                        visible: carController.savedHeadUnits.length === 0
                        x: Theme.horizontalPageMargin
                        width: parent.width - 2 * Theme.horizontalPageMargin
                        wrapMode: Text.WordWrap
                        font.pixelSize: Theme.fontSizeSmall
                        color: Theme.secondaryColor
                        text: qsTranslate("Sailplay", "No saved head units yet. Connected cars will appear here automatically.")
                    }
                    Repeater {
                        model: carController.savedHeadUnits
                        ListItem {
                            width: parent.width
                            contentHeight: huCol.height + Theme.paddingMedium
                            menu: ContextMenu {
                                MenuItem {
                                    text: qsTranslate("Sailplay", "Forget head unit")
                                    onClicked: carController.forgetHeadUnit(modelData.name)
                                }
                            }
                            Column {
                                id: huCol
                                x: Theme.horizontalPageMargin
                                width: parent.width - 2 * Theme.horizontalPageMargin
                                anchors.verticalCenter: parent.verticalCenter
                                Label {
                                    width: parent.width
                                    text: modelData.name || ""
                                    color: Theme.primaryColor
                                    truncationMode: TruncationMode.Fade
                                }
                                Label {
                                    width: parent.width
                                    font.pixelSize: Theme.fontSizeExtraSmall
                                    color: Theme.secondaryColor
                                    text: [modelData.protocol, modelData.declaredDisplay].filter(function(s) { return !!s }).join(" · ")
                                    truncationMode: TruncationMode.Fade
                                }
                            }
                        }
                    }

                    Item { width: 1; height: Theme.paddingLarge }
                    Button {
                        anchors.horizontalCenter: parent.horizontalCenter
                        text: qsTranslate("Sailplay", "Connection guide")
                        onClicked: pageStack.push(connectionGuide)
                    }
                }
                VerticalScrollDecorator {}
            }
        }
    }

    Component {
        id: displayAudioPage
        Page {
            allowedOrientations: Orientation.All
            SilicaFlickable {
                anchors.fill: parent
                contentHeight: col.height + Theme.paddingLarge
                Column {
                    id: col
                    width: parent.width
                    PageHeader { title: qsTranslate("Sailplay", "Display & sound") }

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
                    ComboBox {
                        label: qsTranslate("Sailplay", "Frame rate")
                        currentIndex: carController.projectionFps === 60 ? 1 : 0
                        menu: ContextMenu {
                            MenuItem { text: qsTranslate("Sailplay", "%1 fps").arg(Math.min(30, carController.maximumFps)); onClicked: carController.setProjectionSettings(carController.resolutionIndex, 30) }
                            MenuItem { text: qsTranslate("Sailplay", "%1 fps").arg(60); visible: carController.maximumFps >= 60; onClicked: carController.setProjectionSettings(carController.resolutionIndex, 60) }
                        }
                    }
                    ComboBox {
                        label: qsTranslate("Sailplay", "Video codec")
                        currentIndex: carController.videoCodecIndex === 1
                                      ? 3
                                      : carController.videoEncoderIndex
                        menu: ContextMenu {
                            MenuItem {
                                text: qsTranslate("Sailplay", "Automatic (H.264)")
                                onClicked: { carController.setVideoCodec(0); carController.setVideoEncoder(0) }
                            }
                            MenuItem {
                                text: qsTranslate("Sailplay", "Hardware H.264")
                                onClicked: { carController.setVideoCodec(0); carController.setVideoEncoder(1) }
                            }
                            MenuItem {
                                text: qsTranslate("Sailplay", "Software H.264 (x264)")
                                onClicked: { carController.setVideoCodec(0); carController.setVideoEncoder(2) }
                            }
                            MenuItem {
                                text: qsTranslate("Sailplay", "HEVC (H.265, fallback H.264)")
                                onClicked: { carController.setVideoCodec(1); carController.setVideoEncoder(0) }
                            }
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

                    SectionHeader { text: qsTranslate("Sailplay", "Sound") }
                    ComboBox {
                        label: qsTranslate("Sailplay", "Audio format")
                        currentIndex: carController.audioFormatIndex
                        menu: ContextMenu {
                            MenuItem { text: qsTranslate("Sailplay", "Automatic"); onClicked: carController.setAudioFormat(0) }
                            MenuItem { text: qsTranslate("Sailplay", "PCM (uncompressed)"); onClicked: carController.setAudioFormat(1) }
                            MenuItem { text: qsTranslate("Sailplay", "AAC-LC"); onClicked: carController.setAudioFormat(2) }
                        }
                    }
                    Label {
                        x: Theme.horizontalPageMargin
                        width: parent.width - 2 * Theme.horizontalPageMargin
                        wrapMode: Text.WordWrap
                        font.pixelSize: Theme.fontSizeSmall
                        color: Theme.secondaryColor
                        text: qsTranslate("Sailplay", "Reconnect to apply audio format or encoder changes. The music app stays on the phone; both screens control the same playback.")
                    }
                    Item { width: 1; height: Theme.paddingMedium }
                    Button {
                        anchors.horizontalCenter: parent.horizontalCenter
                        text: qsTranslate("Sailplay", "Reset audio stream")
                        enabled: carController.projectionConnectionState === "projecting"
                        onClicked: carController.resetAudioStream()
                    }
                }
                VerticalScrollDecorator {}
            }
        }
    }

    Component {
        id: appearancePage
        Page {
            allowedOrientations: Orientation.All
            SilicaFlickable {
                anchors.fill: parent
                contentHeight: col.height + Theme.paddingLarge
                Column {
                    id: col
                    width: parent.width
                    PageHeader { title: qsTranslate("Sailplay", "Theme & appearance") }

                    SectionHeader { text: qsTranslate("Sailplay", "Car display theme") }
                    ComboBox {
                        label: qsTranslate("Sailplay", "Driving side")
                        currentIndex: carController.drivingSide === "right" ? 1 : 0
                        menu: ContextMenu {
                            MenuItem { text: qsTranslate("Sailplay", "Left-hand drive (dock on left)"); onClicked: carController.setDrivingSide("left") }
                            MenuItem { text: qsTranslate("Sailplay", "Right-hand drive (dock on right)"); onClicked: carController.setDrivingSide("right") }
                        }
                    }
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
                    Label {
                        id: saveNotice
                        x: Theme.horizontalPageMargin
                        width: parent.width - 2 * Theme.horizontalPageMargin
                        horizontalAlignment: Text.AlignHCenter
                        color: Theme.highlightColor
                    }

                    SectionHeader { text: qsTranslate("Sailplay", "Dashboard") }
                    ComboBox {
                        label: qsTranslate("Sailplay", "Dashboard layout")
                        currentIndex: carController.dashboardMapOnRight ? 1 : 0
                        menu: ContextMenu {
                            MenuItem { text: qsTranslate("Sailplay", "Map on left, music on right"); onClicked: carController.setDashboardMapOnRight(false) }
                            MenuItem { text: qsTranslate("Sailplay", "Music on left, map on right"); onClicked: carController.setDashboardMapOnRight(true) }
                        }
                    }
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

                    SectionHeader { text: qsTranslate("Sailplay", "Car display home apps") }
                    ValueButton {
                        objectName: "appSelectionButton"
                        label: qsTranslate("Sailplay", "Manage displayed apps")
                        value: carController.selectedApps.length.toString()
                        onClicked: pageStack.push(Qt.resolvedUrl("AppSelectionPage.qml"))
                    }

                    SectionHeader { text: qsTranslate("Sailplay", "Car keyboard") }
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

                    SectionHeader { text: qsTranslate("Sailplay", "Non-touchscreen controls") }
                    TextSwitch {
                        objectName: "nonTouchKeyForwardingSwitch"
                        property bool saveFailed: false
                        text: qsTranslate("Sailplay", "Forward knob and button input")
                        description: saveFailed
                                     ? qsTranslate("Sailplay", "Save failed")
                                     : qsTranslate("Sailplay", "Forward hardware rotary knob and D-pad keys to Sailplay (for cars without a touchscreen). Reconnect after changing.")
                        automaticCheck: false
                        checked: carController.nonTouchKeyForwarding
                        onClicked: saveFailed = !carController.setNonTouchKeyForwarding(!checked)
                    }
                    TextSwitch {
                        objectName: "nonTouchReverseVerticalSwitch"
                        property bool saveFailed: false
                        text: qsTranslate("Sailplay", "Reverse vertical direction")
                        description: saveFailed
                                     ? qsTranslate("Sailplay", "Save failed")
                                     : qsTranslate("Sailplay", "Invert rotary knob scrolling and up/down direction. Reconnect after changing.")
                        automaticCheck: false
                        checked: carController.nonTouchReverseVertical
                        onClicked: saveFailed = !carController.setNonTouchReverseVertical(!checked)
                    }
                    TextSwitch {
                        objectName: "nonTouchReverseHorizontalSwitch"
                        property bool saveFailed: false
                        text: qsTranslate("Sailplay", "Reverse horizontal direction")
                        description: saveFailed
                                     ? qsTranslate("Sailplay", "Save failed")
                                     : qsTranslate("Sailplay", "Invert left/right direction for knob tilt and D-pad controls. Reconnect after changing.")
                        automaticCheck: false
                        checked: carController.nonTouchReverseHorizontal
                        onClicked: saveFailed = !carController.setNonTouchReverseHorizontal(!checked)
                    }
                }
                VerticalScrollDecorator {}
            }
        }
    }

    Component {
        id: servicePage
        Page {
            allowedOrientations: Orientation.All
            SilicaFlickable {
                anchors.fill: parent
                contentHeight: col.height + Theme.paddingLarge
                Column {
                    id: col
                    width: parent.width
                    PageHeader { title: qsTranslate("Sailplay", "Service & background") }

                    SectionHeader { text: qsTranslate("Sailplay", "Projection service") }
                    TextSwitch {
                        text: qsTranslate("Sailplay", "Enable Sailplay")
                        description: qsTranslate("Sailplay", "Service status: %1").arg(app.serviceStateText(carController.serviceState))
                        automaticCheck: false
                        checked: carController.serviceRunning
                        enabled: !carController.serviceBusy
                        onClicked: carController.setServiceRunning(!checked)
                    }
                    Label {
                        x: Theme.horizontalPageMargin
                        width: parent.width - 2 * Theme.horizontalPageMargin
                        visible: text.length > 0
                        wrapMode: Text.WordWrap
                        color: Theme.highlightColor
                        text: carController.serviceError
                    }

                    SectionHeader { text: qsTranslate("Sailplay", "Connectivity shortcuts") }
                    ValueButton {
                        label: qsTranslate("Sailplay", "Bluetooth settings")
                        value: qsTranslate("Sailplay", "Open")
                        onClicked: carController.openConnectionSettings(true)
                    }
                    ValueButton {
                        label: qsTranslate("Sailplay", "Wi-Fi settings")
                        value: qsTranslate("Sailplay", "Open")
                        onClicked: carController.openConnectionSettings(false)
                    }
                }
                VerticalScrollDecorator {}
            }
        }
    }

    Component {
        id: advancedPage
        Page {
            id: advPage
            allowedOrientations: Orientation.All
            property string statusMessage: ""
            RemorsePopup { id: clearCacheRemorse }
            SilicaFlickable {
                anchors.fill: parent
                contentHeight: col.height + Theme.paddingLarge
                Column {
                    id: col
                    width: parent.width
                    PageHeader { title: qsTranslate("Sailplay", "Advanced settings") }

                    SectionHeader { text: qsTranslate("Sailplay", "Diagnostics & maintenance") }
                    TextSwitch {
                        text: qsTranslate("Sailplay", "Collect diagnostic logs")
                        description: qsTranslate("Sailplay", "Save local connection logs for troubleshooting. Logs are never uploaded automatically even when enabled.")
                        automaticCheck: false
                        checked: carController.loggingEnabled
                        onClicked: {
                            var ok = carController.setLoggingEnabled(!checked)
                            if (!ok)
                                advPage.statusMessage = qsTranslate("Sailplay", "Could not save diagnostic logging setting")
                            else
                                advPage.statusMessage = ""
                        }
                    }
                    ValueButton {
                        visible: carController.loggingEnabled
                        label: qsTranslate("Sailplay", "Export diagnostic log")
                        description: qsTranslate("Sailplay", "Save recent service logs and session state to Documents")
                        value: qsTranslate("Sailplay", "Export")
                        onClicked: {
                            var saved = carController.exportDiagnosticLog()
                            advPage.statusMessage = saved
                                ? qsTranslate("Sailplay", "Saved: %1").arg(saved)
                                : qsTranslate("Sailplay", "Failed to export diagnostic log")
                        }
                    }
                    ValueButton {
                        label: qsTranslate("Sailplay", "Clear pairing cache")
                        description: qsTranslate("Sailplay", "Remove cached AirPlay identity and saved head-unit list")
                        value: qsTranslate("Sailplay", "Clear")
                        onClicked: clearCacheRemorse.execute(qsTranslate("Sailplay", "Clearing pairing cache"), function() {
                            var ok = carController.clearPairingCache()
                            advPage.statusMessage = ok
                                ? qsTranslate("Sailplay", "Pairing cache cleared")
                                : qsTranslate("Sailplay", "Some cache files could not be removed")
                        })
                    }
                    Label {
                        visible: advPage.statusMessage.length > 0
                        x: Theme.horizontalPageMargin
                        width: parent.width - 2 * Theme.horizontalPageMargin
                        wrapMode: Text.WordWrap
                        font.pixelSize: Theme.fontSizeSmall
                        color: Theme.highlightColor
                        text: advPage.statusMessage
                    }
                }
                VerticalScrollDecorator {}
            }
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
            property int elapsedSeconds: 0

            readonly property var session: carController.projectionSession || ({})
            readonly property bool isProjecting: carController.projectionConnectionState === "projecting"
            readonly property bool isActive: carController.projectionConnectionState !== "idle"

            function openConnectionGuide() {
                initialGuideDelay.stop()
                pageStack.push(connectionGuide)
            }

            function refreshElapsed() {
                var started = Number(session.connectedAt || 0)
                if (isProjecting && started > 0) {
                    var nowSec = Math.floor(Date.now() / 1000)
                    elapsedSeconds = Math.max(0, nowSec - started)
                } else {
                    elapsedSeconds = 0
                }
            }

            onStatusChanged: {
                if (status !== PageStatus.Active || initialGuideHandled) return
                initialGuideHandled = true
                if (!carController.connectionGuideCompleted()) initialGuideDelay.start()
            }

            Timer {
                id: elapsedTimer
                interval: 1000
                repeat: true
                running: page.isProjecting && Qt.application.active
                onTriggered: page.refreshElapsed()
            }

            Connections {
                target: carController
                onProjectionProtocolChanged: page.refreshElapsed()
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
                contentHeight: content.height + Theme.paddingLarge
                PullDownMenu {
                    MenuItem {
                        objectName: "resetAudioMenuItem"
                        text: qsTranslate("Sailplay", "Reset audio stream")
                        enabled: page.isProjecting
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
                    spacing: Theme.paddingMedium

                    PageHeader {
                        title: "Sailplay"
                        description: app.serviceStateText(carController.serviceState)
                    }

                    // Main connection status card
                    Rectangle {
                        x: Theme.horizontalPageMargin
                        width: parent.width - 2 * Theme.horizontalPageMargin
                        height: statusCardCol.height + 2 * Theme.paddingLarge
                        radius: Theme.paddingMedium
                        color: Theme.rgba(Theme.highlightBackgroundColor, page.isProjecting ? 0.22 : 0.10)
                        border.width: 1
                        border.color: Theme.rgba(page.isProjecting ? Theme.highlightColor : Theme.primaryColor, 0.25)

                        Column {
                            id: statusCardCol
                            x: Theme.paddingLarge
                            y: Theme.paddingLarge
                            width: parent.width - 2 * Theme.paddingLarge
                            spacing: Theme.paddingMedium

                            Row {
                                width: parent.width
                                spacing: Theme.paddingMedium

                                Rectangle {
                                    width: Theme.iconSizeLarge
                                    height: Theme.iconSizeLarge
                                    radius: width / 2
                                    color: Theme.rgba(page.isProjecting ? "#22c55e" : Theme.highlightColor, 0.18)
                                    border.width: 2
                                    border.color: page.isProjecting ? "#22c55e" : Theme.rgba(Theme.highlightColor, 0.6)
                                    anchors.verticalCenter: parent.verticalCenter

                                    Label {
                                        anchors.centerIn: parent
                                        text: page.isProjecting ? "✓" : (page.isActive ? "…" : "•")
                                        color: page.isProjecting ? "#22c55e" : Theme.highlightColor
                                        font.pixelSize: Theme.fontSizeLarge
                                        font.bold: true
                                    }
                                }

                                Column {
                                    width: parent.width - Theme.iconSizeLarge - Theme.paddingMedium
                                    anchors.verticalCenter: parent.verticalCenter
                                    spacing: Theme.paddingSmall / 2

                                    Label {
                                        width: parent.width
                                        text: (page.session.deviceName && page.session.deviceName.length > 0)
                                              ? page.session.deviceName
                                              : (carController.activeProjectionProtocol || qsTranslate("Sailplay", "Waiting for car"))
                                        color: Theme.primaryColor
                                        font.pixelSize: Theme.fontSizeLarge
                                        font.family: Theme.fontFamilyHeading
                                        truncationMode: TruncationMode.Fade
                                    }

                                    Row {
                                        width: parent.width
                                        spacing: Theme.paddingMedium
                                        Label {
                                            text: app.projectionStateText()
                                            color: page.isProjecting ? "#4ade80" : Theme.highlightColor
                                            font.pixelSize: Theme.fontSizeSmall
                                        }
                                        Label {
                                            visible: page.isProjecting && page.elapsedSeconds > 0
                                            text: app.formatDuration(page.elapsedSeconds)
                                            color: Theme.primaryColor
                                            font.pixelSize: Theme.fontSizeSmall
                                            font.bold: true
                                        }
                                    }

                                    Label {
                                        visible: !!(page.session.deviceModel && page.session.deviceModel.length > 0)
                                        width: parent.width
                                        text: page.session.deviceModel || ""
                                        color: Theme.secondaryColor
                                        font.pixelSize: Theme.fontSizeExtraSmall
                                        truncationMode: TruncationMode.Fade
                                    }
                                }
                            }

                            Button {
                                anchors.horizontalCenter: parent.horizontalCenter
                                width: Math.min(parent.width, Theme.buttonWidthLarge)
                                text: carController.serviceBusy
                                      ? qsTranslate("Sailplay", "Processing…")
                                      : (carController.serviceRunning
                                         ? qsTranslate("Sailplay", "Connect / reconnect to car")
                                         : qsTranslate("Sailplay", "Enable Sailplay"))
                                enabled: !carController.serviceBusy
                                onClicked: {
                                    if (carController.serviceRunning)
                                        carController.connectCar()
                                    else
                                        carController.setServiceRunning(true)
                                }
                            }

                            Label {
                                width: parent.width
                                visible: text.length > 0
                                wrapMode: Text.WordWrap
                                color: Theme.highlightColor
                                font.pixelSize: Theme.fontSizeSmall
                                text: carController.serviceError
                            }
                        }
                    }

                    // Live session & stages card (visible when connecting/projecting)
                    Rectangle {
                        visible: page.isActive
                        x: Theme.horizontalPageMargin
                        width: parent.width - 2 * Theme.horizontalPageMargin
                        height: liveSessionCol.height + 2 * Theme.paddingMedium
                        radius: Theme.paddingMedium
                        color: Theme.rgba(Theme.highlightBackgroundColor, 0.08)
                        border.width: 1
                        border.color: Theme.rgba(Theme.primaryColor, 0.15)

                        Column {
                            id: liveSessionCol
                            x: Theme.paddingMedium
                            y: Theme.paddingMedium
                            width: parent.width - 2 * Theme.paddingMedium
                            spacing: Theme.paddingSmall

                            Row {
                                width: parent.width
                                Label {
                                    width: parent.width * 0.65
                                    text: "• " + qsTranslate("Sailplay", "Connection stages")
                                    color: Theme.highlightColor
                                    font.pixelSize: Theme.fontSizeSmall
                                    font.bold: true
                                }
                                Label {
                                    width: parent.width * 0.35
                                    horizontalAlignment: Text.AlignRight
                                    text: qsTranslate("Sailplay", "Live session")
                                    color: Theme.secondaryColor
                                    font.pixelSize: Theme.fontSizeExtraSmall
                                }
                            }

                            Label {
                                width: parent.width
                                wrapMode: Text.WordWrap
                                font.pixelSize: Theme.fontSizeExtraSmall
                                color: Theme.primaryColor
                                text: (page.session.controlReady ? "Control ✓" : "Control …")
                                      + "  ·  "
                                      + (page.session.videoReady ? "Video ✓" : "Video …")
                                      + "  ·  "
                                      + (page.session.audioReady ? "Audio ✓" : "Audio …")
                            }

                            Label {
                                visible: !!(page.session.declaredDisplay && page.session.declaredDisplay.length > 0)
                                width: parent.width
                                wrapMode: Text.WordWrap
                                font.pixelSize: Theme.fontSizeExtraSmall
                                color: Theme.secondaryColor
                                text: qsTranslate("Sailplay", "Car display: %1").arg(page.session.declaredDisplay || "")
                            }

                            Label {
                                visible: carController.projectionResolutions.length > 0
                                width: parent.width
                                wrapMode: Text.WordWrap
                                font.pixelSize: Theme.fontSizeExtraSmall
                                color: Theme.secondaryColor
                                text: qsTranslate("Sailplay", "Output: %1 · %2 fps")
                                      .arg(carController.projectionResolutions[carController.resolutionIndex] || carController.projectionResolutions[0] || "")
                                      .arg(carController.projectionFps)
                            }
                        }
                    }

                    SectionHeader { text: qsTranslate("Sailplay", "Settings") }

                    ValueButton {
                        label: qsTranslate("Sailplay", "My head unit")
                        description: qsTranslate("Sailplay", "Head unit profile, protocol and connection guide")
                        value: (carController.selectedHeadUnitProfile && carController.selectedHeadUnitProfile.label)
                               ? qsTranslate("Sailplay", carController.selectedHeadUnitProfile.label)
                               : (carController.activeProjectionProtocol || "")
                        onClicked: pageStack.push(myCarPage)
                    }

                    ValueButton {
                        label: qsTranslate("Sailplay", "Display & sound")
                        description: qsTranslate("Sailplay", "Resolution, frame rate, keyboard and audio")
                        value: carController.projectionResolutions.length > 0
                               ? (carController.projectionResolutions[carController.resolutionIndex] || "")
                               : ""
                        onClicked: pageStack.push(displayAudioPage)
                    }

                    ValueButton {
                        label: qsTranslate("Sailplay", "Theme & appearance")
                        description: qsTranslate("Sailplay", "Car theme, weather, lyrics and home apps")
                        value: carController.selectedApps.length.toString()
                        onClicked: pageStack.push(appearancePage)
                    }

                    ValueButton {
                        label: qsTranslate("Sailplay", "Service & background")
                        description: qsTranslate("Sailplay", "Background service, Bluetooth and Wi-Fi")
                        value: app.serviceStateText(carController.serviceState)
                        onClicked: pageStack.push(servicePage)
                    }

                    ValueButton {
                        label: qsTranslate("Sailplay", "Advanced settings")
                        description: qsTranslate("Sailplay", "Updates and application info")
                        onClicked: pageStack.push(advancedPage)
                    }
                }
                VerticalScrollDecorator {}
            }
        }
    }
}
