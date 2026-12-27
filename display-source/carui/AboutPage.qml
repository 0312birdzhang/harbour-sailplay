import QtQuick 2.0
import Sailfish.Silica 1.0

Page {
    id: aboutPage
    objectName: "sailplayAboutPage"
    allowedOrientations: Orientation.All
    property int diagnosticTapCount: 0
    property bool autoCheckUpdates: false
    property bool autoCheckHandled: false
    readonly property bool diagnosticsUnlocked: carController.loggingEnabled || diagnosticTapCount >= 10
    onStatusChanged: {
        if (status === PageStatus.Active && autoCheckUpdates && !autoCheckHandled) {
            autoCheckHandled = true
            checkForUpdates()
        }
    }
    property bool checkingUpdate: false
    property string updateStatus: ""
    property bool updateStatusIsError: false
    property var activeUpdateXhr: null

    Timer {
        id: updateTimeoutTimer
        interval: 15000
        repeat: false
        onTriggered: {
            if (aboutPage.activeUpdateXhr) {
                var req = aboutPage.activeUpdateXhr
                aboutPage.activeUpdateXhr = null
                req.onreadystatechange = null
                req.abort()
            }
            aboutPage.checkingUpdate = false
            aboutPage.updateStatusIsError = true
            aboutPage.updateStatus = qsTranslate("Sailplay", "Update check timed out")
        }
    }

    Component.onDestruction: {
        updateTimeoutTimer.stop()
        if (activeUpdateXhr) {
            activeUpdateXhr.onreadystatechange = null
            activeUpdateXhr.abort()
            activeUpdateXhr = null
        }
    }

    function diagnosticTap() {
        diagnosticTapCount = Math.min(10, diagnosticTapCount + 1)
    }

    function parseNumericParts(segment) {
        var parts = String(segment || "").split(".")
        var nums = []
        for (var i = 0; i < parts.length; ++i) {
            var n = parseInt(parts[i], 10)
            nums.push(isNaN(n) ? 0 : n)
        }
        return nums
    }

    function parseVersionParts(raw) {
        var cleaned = String(raw || "").trim().replace(/^[vV]/, "")
        var dashIndex = cleaned.indexOf("-")
        var mainPart = dashIndex === -1 ? cleaned : cleaned.slice(0, dashIndex)
        var releasePart = dashIndex === -1 ? "" : cleaned.slice(dashIndex + 1)
        var release = /^\d+(\.\d+)*$/.test(releasePart) ? parseNumericParts(releasePart) : []
        return {
            main: parseNumericParts(mainPart),
            release: release
        }
    }

    function compareNumericParts(a, b) {
        var len = Math.max(a.length, b.length)
        for (var i = 0; i < len; ++i) {
            var av = i < a.length ? a[i] : 0
            var bv = i < b.length ? b[i] : 0
            if (av > bv) return 1
            if (av < bv) return -1
        }
        return 0
    }

    function compareVersions(latest, current) {
        var a = parseVersionParts(latest)
        var b = parseVersionParts(current)
        var mainCmp = compareNumericParts(a.main, b.main)
        if (mainCmp !== 0) return mainCmp
        return compareNumericParts(a.release, b.release)
    }

    function checkForUpdates() {
        if (checkingUpdate)
            return
        checkingUpdate = true
        updateStatusIsError = false
        updateStatus = qsTranslate("Sailplay", "Checking for updates...")

        var xhr = new XMLHttpRequest()
        activeUpdateXhr = xhr
        updateTimeoutTimer.restart()
        xhr.open("GET", "https://api.github.com/repos/0312birdzhang/harbour-sailplay/releases/latest")
        xhr.setRequestHeader("Accept", "application/vnd.github+json")
        xhr.onreadystatechange = function() {
            if (xhr.readyState !== XMLHttpRequest.DONE)
                return
            if (activeUpdateXhr !== xhr)
                return
            activeUpdateXhr = null
            updateTimeoutTimer.stop()
            checkingUpdate = false
            if (xhr.status === 404) {
                updateStatusIsError = false
                updateStatus = qsTranslate("Sailplay", "No updates available")
                return
            }
            if (xhr.status !== 200) {
                updateStatusIsError = true
                updateStatus = qsTranslate("Sailplay", "Could not check for updates (HTTP %1)").arg(xhr.status)
                return
            }
            try {
                var data = JSON.parse(xhr.responseText)
                var latestTag = data.tag_name || data.name || ""
                if (!latestTag || compareVersions(latestTag, carController.packageVersion) <= 0) {
                    updateStatusIsError = false
                    updateStatus = qsTranslate("Sailplay", "No updates available")
                    return
                }
                var downloadUrl = data.html_url || "https://github.com/0312birdzhang/harbour-sailplay/releases"
                var downloadName = ""
                if (data.assets && data.assets.length > 0) {
                    for (var i = 0; i < data.assets.length; ++i) {
                        var asset = data.assets[i]
                        if (asset && asset.browser_download_url && String(asset.name || "").indexOf(".rpm") !== -1) {
                            downloadUrl = asset.browser_download_url
                            downloadName = asset.name || ""
                            break
                        }
                    }
                }
                updateStatus = ""
                pageStack.push(Qt.resolvedUrl("UpdatePage.qml"), {
                    version: latestTag,
                    currentVersion: carController.packageVersion,
                    releaseNotes: data.body || "",
                    downloadUrl: downloadUrl,
                    downloadName: downloadName,
                    releaseUrl: data.html_url || ""
                })
            } catch (e) {
                updateStatusIsError = true
                updateStatus = qsTranslate("Sailplay", "Could not parse update response")
            }
        }
        xhr.send()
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
            Row {
                anchors.horizontalCenter: parent.horizontalCenter
                spacing: Theme.paddingMedium
                Button {
                    preferredWidth: Theme.buttonWidthSmall
                    text: qsTranslate("Sailplay", "Source code")
                    onClicked: Qt.openUrlExternally("https://github.com/0312birdzhang/harbour-sailplay")
                }
                Button {
                    objectName: "sailplayCheckUpdateButton"
                    preferredWidth: Theme.buttonWidthSmall
                    enabled: !aboutPage.checkingUpdate
                    text: qsTranslate("Sailplay", "Check for updates")
                    onClicked: aboutPage.checkForUpdates()
                }
            }
            Label {
                objectName: "sailplayUpdateStatus"
                visible: aboutPage.updateStatus.length > 0
                x: Theme.horizontalPageMargin
                width: parent.width - 2 * x
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontSizeSmall
                color: aboutPage.updateStatusIsError ? Theme.errorColor : Theme.secondaryHighlightColor
                text: aboutPage.updateStatus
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
                    { name: "HyperCar", url: "https://github.com/fw867/hypercar", detail: qsTranslate("Sailplay", "Head-unit profiles, HEVC negotiation and phone UI reference") },
                    { name: "CarDeck", url: "https://github.com/shaonialife/cardeck", detail: qsTranslate("Sailplay", "Wireless CarPlay protocol notes and multi-vehicle compatibility reference") },
                    { name: "Qt", url: "https://www.qt.io/", detail: qsTranslate("Sailplay", "Application UI and music controls") },
                    { name: "Sailfish Silica", url: "https://docs.sailfishos.org/Reference/Silica/", detail: qsTranslate("Sailplay", "Application UI and music controls") },
                    { name: "Amber.Mpris", url: "https://github.com/sailfishos/amber-mpris", detail: qsTranslate("Sailplay", "Application UI and music controls") },
                    { name: "droidmedia", url: "https://github.com/sailfishos/droidmedia", detail: qsTranslate("Sailplay", "Hardware H.264 and HEVC video encoding") },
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
