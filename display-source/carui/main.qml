import QtQuick 2.0
import QtQuick.Window 2.0
import Sailfish.Silica 1.0 as Silica
import Amber.Mpris 1.0

Window {
    id: projectionWindow
    visible: true; width: Number(Qt.application.arguments[2] || 1920); height: Number(Qt.application.arguments[3] || 720); color: carPalette.gradientMiddle
    Component.onCompleted: carController.restoreShellView()
    title: "Sailife UI" // Compositor fullscreen-shell identifier.
    Item {
    CarPalette { id: carPalette }
    id: root
    focus: true
    Keys.onPressed: focusNav.handleKey(event)
    property bool portrait: projectionWindow.height > projectionWindow.width
    property real physicalWidthMm: Number(safeInsets.widthPhysical || 0)
    property real physicalHeightMm: Number(safeInsets.heightPhysical || 0)
    property bool hasPhysicalSize: physicalWidthMm >= 50 && physicalHeightMm >= 50
    property real displayPpi: hasPhysicalSize
                              ? Math.min(projectionWindow.width / (physicalWidthMm / 25.4),
                                         projectionWindow.height / (physicalHeightMm / 25.4))
                              : 0
    property real fallbackScale: portrait
                                 ? Math.min(projectionWindow.width / 720, projectionWindow.height / 960)
                                 : Math.min(projectionWindow.width / 960, projectionWindow.height / 720)
    property real maxLogicalScale: portrait
                                   ? Math.min(projectionWindow.width / 720, projectionWindow.height / 960)
                                   : Math.min(projectionWindow.width / 960, projectionWindow.height / 720)
    width: projectionWindow.width / scale; height: projectionWindow.height / scale
    scale: Math.max(0.55, Math.min(hasPhysicalSize ? (displayPpi / 160.0) : fallbackScale, maxLogicalScale, 2.0))
    transformOrigin: Item.TopLeft
    property string clockText: Qt.formatDateTime(new Date(), "hh:mm")
    property var status: carController.status
    property var safeInsets: carController.safeAreaInsets
    property real safeScaleX: safeInsets.nativeWidth > 0 ? projectionWindow.width / safeInsets.nativeWidth : 1
    property real safeScaleY: safeInsets.nativeHeight > 0 ? projectionWindow.height / safeInsets.nativeHeight : 1
    property int rawSafeLeft: Math.round(Math.max(0, (safeInsets.left || 0) * safeScaleX))
    property int rawSafeTop: Math.round(Math.max(0, (safeInsets.top || 0) * safeScaleY))
    property int rawSafeRight: Math.round(Math.max(0, (safeInsets.right || 0) * safeScaleX))
    property int rawSafeBottom: Math.round(Math.max(0, (safeInsets.bottom || 0) * safeScaleY))
    property bool safeValid: projectionWindow.width - rawSafeLeft - rawSafeRight >= Math.round(320 * scale)
                             && projectionWindow.height - rawSafeTop - rawSafeBottom >= Math.round(240 * scale)
    property real safeLeft: safeValid ? rawSafeLeft / scale : 0
    property real safeTop: safeValid ? rawSafeTop / scale : 0
    property real safeRight: safeValid ? rawSafeRight / scale : 0
    property real safeBottom: safeValid ? rawSafeBottom / scale : 0
    property var apps: carController.tiles
    property int gridColumns: Math.max(1, Math.min(6, Math.floor((safeArea.contentW - 64) / 350)))
    property int gridRows: Math.max(1, Math.min(4, Math.floor((safeArea.contentH - 114) / 270)))
    property int pageSize: gridColumns * gridRows
    property int pageCount: Math.max(1, Math.ceil((apps.length + 3) / pageSize))
    property bool settingsOpen: false
    onSettingsOpenChanged: focusNav.scheduleRefresh()
    onPageCountChanged: if (pages.currentIndex >= pageCount) pages.goToPage(pageCount - 1)
    property int battery: status.battery === undefined ? -1 : status.battery
    property int mobile: status.mobileStrength === undefined ? -1 : status.mobileStrength
    property string notice: ""
    Timer { id: noticeTimer; interval: 5000; onTriggered: root.notice = "" }
    Timer { interval: 15000; running: true; repeat: true; onTriggered: root.clockText = Qt.formatDateTime(new Date(), "hh:mm") }
    Rectangle {
        anchors.fill: parent
        gradient: Gradient {
            GradientStop { position: 0; color: carPalette.gradientTop }
            GradientStop { position: 0.55; color: carPalette.gradientMiddle }
            GradientStop { position: 1; color: carPalette.gradientBottom }
        }
    }
    Image {
        objectName: "ambienceBackground"
        anchors.fill: parent
        visible: source != "" && status === Image.Ready
        source: carPalette.wallpaper
        smooth: true; asynchronous: true
    }
    Item {
        id: safeArea
        objectName: "safeArea"
        x: root.safeLeft
        y: root.safeTop
        width: Math.max(320, root.width - root.safeLeft - root.safeRight)
        height: Math.max(240, root.height - root.safeTop - root.safeBottom)
        readonly property bool bottomDock: root.portrait
        readonly property bool rightDock: !bottomDock && carController.drivingSide === "right"
        readonly property real contentX: (!bottomDock && !rightDock) ? dock.width : 0
        readonly property real contentW: bottomDock ? width : Math.max(180, width - dock.width)
        readonly property real contentH: bottomDock ? Math.max(180, height - dock.height) : height
    Item {
        id: dock
        readonly property real sideW: Math.round(140 * root.scale) / root.scale
        readonly property real bottomH: Math.round(112 * root.scale) / root.scale
        x: safeArea.bottomDock ? 0 : (safeArea.rightDock ? safeArea.width - sideW : 0)
        y: safeArea.bottomDock ? safeArea.height - bottomH : 0
        width: safeArea.bottomDock ? safeArea.width : sideW
        height: safeArea.bottomDock ? bottomH : safeArea.height
        Rectangle {
            id: dockPill
            x: safeArea.bottomDock ? 16 : (safeArea.rightDock ? 0 : 12)
            y: safeArea.bottomDock ? 0 : 16
            width: safeArea.bottomDock ? parent.width - 32 : parent.width - 12
            height: safeArea.bottomDock ? parent.height - 12 : parent.height - 32
            radius: 22
            clip: true
            color: carPalette.ambience ? carPalette.surface : carPalette.dock
            border.width: carPalette.ambience ? 1 : 0
            border.color: Qt.rgba(carPalette.text.r, carPalette.text.g, carPalette.text.b, carPalette.day ? 0.12 : 0.16)
            readonly property int appTop: 176
            readonly property int appStep: 112
            readonly property int appLeft: 176
            readonly property int bottomAppSize: Math.max(56, Math.min(78, Math.round(height - 16)))
            readonly property int bottomAppStep: bottomAppSize + 14
            readonly property int appSlots: safeArea.bottomDock
                ? Math.max(2, Math.floor(Math.max(0, width - appLeft - (bottomAppSize + 24)) / bottomAppStep))
                : Math.max(3, Math.floor((Math.max(0, height - appTop - 108) + (appStep - 90)) / appStep))
            Text {
                x: safeArea.bottomDock ? 16 : Math.round((parent.width - width) / 2)
                y: safeArea.bottomDock ? 10 : 14
                text: root.clockText; color: carPalette.text
                font.pixelSize: safeArea.bottomDock ? 28 : 36; font.bold: true
            }
            Row {
                x: safeArea.bottomDock ? 16 : Math.round((parent.width - width) / 2)
                y: safeArea.bottomDock ? 46 : 70
                spacing: 7
                Row {
                    visible: root.status.mobileSupported === true; spacing: 3; height: 24
                    Repeater {
                        model: 4
                        Rectangle {
                            width: 7; height: 7 + index * 5; anchors.bottom: parent.bottom; radius: 1
                            color: root.mobile >= (index + 1) * 25 ? carPalette.text : carPalette.disabled
                        }
                    }
                }
                Text { visible: root.status.mobileSupported === true; width: 33; text: root.mobile < 0 ? "—" : (root.status.mobileType || ""); color: carPalette.text; font.pixelSize: 18; anchors.verticalCenter: parent.verticalCenter }
                Canvas {
                    width: 32; height: 27
                    property int strength: root.status.wifiConnected ? root.status.wifiStrength : -1
                    onStrengthChanged: requestPaint()
                    property color ink: carPalette.text
                    property color dim: carPalette.disabled
                    onInkChanged: requestPaint()
                    onDimChanged: requestPaint()
                    onPaint: {
                        var c = getContext("2d"); c.clearRect(0, 0, width, height); c.lineWidth = 3; c.lineCap = "round"
                        for (var i = 0; i < 3; i++) {
                            c.strokeStyle = strength >= (i * 33 + 1) ? carPalette.text : carPalette.disabled
                            c.beginPath(); c.arc(16, 25, 6 + i * 7, Math.PI * 1.24, Math.PI * 1.76); c.stroke()
                        }
                        c.fillStyle = strength >= 0 ? carPalette.text : carPalette.disabled; c.beginPath(); c.arc(16, 24, 2, 0, Math.PI * 2); c.fill()
                    }
                }
            }
            Row {
                x: safeArea.bottomDock ? 16 : Math.round((parent.width - width) / 2)
                y: safeArea.bottomDock ? 74 : 112
                spacing: 8
                Rectangle {
                    width: 38; height: 20; radius: 4; color: "transparent"; border.width: 2; border.color: root.battery >= 0 ? carPalette.text : carPalette.disabled
                    Rectangle { x: 4; y: 4; height: 12; width: Math.max(0, 30 * root.battery / 100); radius: 1; color: root.status.charging ? "#55dc83" : root.battery <= 20 ? "#ff675c" : carPalette.text }
                    Rectangle { x: 39; y: 6; width: 3; height: 8; radius: 1; color: carPalette.batteryCap }
                    Text { anchors.centerIn: parent; text: root.status.charging ? "ϟ" : ""; color: "#14251a"; font.pixelSize: 20 }
                }
                Text { text: root.battery < 0 ? "—" : root.battery + "%"; color: carPalette.text; font.pixelSize: 18 }
            }
            Repeater {
                model: carController.dockApps.slice(0, dockPill.appSlots)
                Rectangle {
                    width: safeArea.bottomDock ? dockPill.bottomAppSize : 90
                    height: safeArea.bottomDock ? dockPill.bottomAppSize : 90
                    x: safeArea.bottomDock ? dockPill.appLeft + index * dockPill.bottomAppStep : Math.round((parent.width - width) / 2)
                    y: safeArea.bottomDock ? Math.round((parent.height - height) / 2) : dockPill.appTop + index * dockPill.appStep
                    radius: safeArea.bottomDock ? 18 : 21
                    color: dockTouch.pressed ? carPalette.pressed : carPalette.ambience && modelData.icon ? "transparent" : carPalette.surface
                    Image { anchors.centerIn: parent; width: Math.round(parent.width * 0.86); height: Math.round(parent.height * 0.86); fillMode: Image.PreserveAspectFit; source: modelData.icon ? "file://" + modelData.icon : ""; visible: source !== "" }
                    Text { anchors.centerIn: parent; text: modelData.icon ? "" : modelData.name.charAt(0); color: carPalette.text; font.pixelSize: safeArea.bottomDock ? 30 : 38 }
                    // The ambience glow marks the application on screen.
                    Silica.GlassItem {
                        objectName: "dockActiveGlow"
                        visible: modelData.appId !== "" && (carController.currentApp === modelData.appId
                            || (carController.musicActive && carController.lastMusicApp === modelData.appId))
                        anchors.horizontalCenter: parent.horizontalCenter; y: parent.height - height / 2 + 6
                        width: 52; height: 52
                        color: carPalette.highlightColor; backgroundColor: carPalette.glowBackgroundColor; falloffRadius: 0.2; radius: 0.2; cache: false
                    }
                    MouseArea { id: dockTouch; anchors.fill: parent; onClicked: { root.settingsOpen = false; carController.dockClicked(modelData.appId) } }
                }
            }
            Rectangle {
                width: safeArea.bottomDock ? dockPill.bottomAppSize : 90
                height: safeArea.bottomDock ? dockPill.bottomAppSize : 86
                x: safeArea.bottomDock ? parent.width - width - 12 : Math.round((parent.width - width) / 2)
                y: safeArea.bottomDock ? Math.round((parent.height - height) / 2) : parent.height - 96
                radius: safeArea.bottomDock ? 18 : 22
                color: homeTouch.pressed ? carPalette.pressed : "transparent"
                Grid { id: homeGrid; visible: carController.dashboardActive || (!carController.returnToDashboard && (carController.musicActive || carController.currentApp !== "")); anchors.centerIn: parent; columns: 3; spacing: 5; Repeater { model: 9; Rectangle { width: 11; height: 11; radius: 3; color: carPalette.text } } }
                Text { visible: !homeGrid.visible; anchors.centerIn: parent; text: "◫"; color: carPalette.text; font.pixelSize: safeArea.bottomDock ? 34 : 42 }
                MouseArea { id: homeTouch; anchors.fill: parent; onClicked: { if (root.settingsOpen) { root.settingsOpen = false; return } carController.homeClicked() } }
            }
        }
    }
    Silica.SlideshowView {
        id: pages
        visible: carController.currentApp === "" && !carController.dashboardActive && !carController.musicActive && !root.settingsOpen
        x: safeArea.contentX; width: safeArea.contentW; height: safeArea.contentH - 66
        itemWidth: width; itemHeight: height
        orientation: Qt.Horizontal
        function goToPage(page) {
            currentIndex = Math.max(0, Math.min(root.pageCount - 1, page))
        }
        clip: true; model: root.pageCount
        delegate: Item {
            width: pages.width; height: pages.height
            property int pageIndex: index
            Grid {
                anchors.centerIn: parent
                columns: root.gridColumns
                property real cellWidth: (pages.width - 64) / columns
                property real cellHeight: Math.min(330, (pages.height - 48) / root.gridRows)
                Repeater {
                    model: root.pageSize
                    Item {
                        property int appIndex: parent.parent.pageIndex * root.pageSize + index - 3
                        property bool oem: appIndex === -3
                        property bool nowPlaying: appIndex === -2
                        property bool carSettings: appIndex === -1
                        objectName: nowPlaying ? "nowPlayingTile" : carSettings ? "carSettingsTile" : ""
                        property var entry: appIndex >= 0 && appIndex < root.apps.length ? root.apps[appIndex] : null
                        opacity: oem || nowPlaying || carSettings || entry !== null ? 1 : 0
                        enabled: oem || nowPlaying || carSettings || entry !== null
                        width: parent.cellWidth; height: parent.cellHeight
                        property real iconSize: Math.min(156, width * 0.55, height * 0.55)
                        property real labelSize: Math.min(31, iconSize * 0.23)
                        property real labelGap: iconSize * 0.12
                        property real tileTop: (height - iconSize - labelGap - labelSize * 1.3) / 2
                        Rectangle {
                            y: parent.tileTop; anchors.horizontalCenter: parent.horizontalCenter
                            width: parent.iconSize; height: width; radius: width * 34 / 156; color: oem ? carPalette.oem : nowPlaying ? "#e9553d" : carSettings ? "#5c6b7a" : carPalette.ambience && entry && entry.icon ? "transparent" : carPalette.tile; opacity: appTouch.pressed ? 0.65 : 1
                            Image { anchors.fill: parent; anchors.margins: 8; fillMode: Image.PreserveAspectFit; source: entry && entry.icon ? "file://" + entry.icon : ""; visible: !oem && !carSettings && source !== "" }
                            Text { anchors.centerIn: parent; visible: !oem && !carSettings && entry && !entry.icon; text: entry ? entry.name.charAt(0) : ""; font.pixelSize: parent.width * 76 / 156; color: carPalette.text }
                            Silica.Icon {
                                anchors.centerIn: parent
                                width: parent.width * 0.58; height: width
                                visible: carSettings
                                color: "#ffffff"
                                source: "image://theme/icon-m-developer-mode"
                            }
                            Canvas {
                                anchors.centerIn: parent; width: parent.width; height: parent.height
                                visible: nowPlaying
                                onPaint: {
                                    var c=getContext("2d"); c.clearRect(0,0,width,height)
                                    c.strokeStyle="white"; c.lineWidth=width*.045
                                    c.beginPath(); c.arc(width*.5,height*.5,width*.32,0,Math.PI*2); c.stroke()
                                    c.fillStyle="white"; c.beginPath()
                                    c.moveTo(width*.44,height*.32); c.lineTo(width*.44,height*.68)
                                    c.lineTo(width*.70,height*.5); c.closePath(); c.fill()
                                }
                            }
                            Canvas {
                                anchors.centerIn: parent; width: 112; height: 98; visible: oem
                                scale: parent.width / 156
                                property color ink: carPalette.text
                                onInkChanged: requestPaint()
                                onPaint: {
                                    var c = getContext("2d"); c.lineWidth = 5; c.strokeStyle = carPalette.text; c.lineJoin = "round"
                                    c.beginPath(); c.moveTo(15, 45); c.lineTo(29, 17); c.lineTo(83, 17); c.lineTo(97, 45); c.closePath(); c.stroke()
                                    c.strokeRect(12, 45, 88, 34); c.fillStyle = carPalette.text
                                    c.fillRect(17, 55, 15, 6); c.fillRect(80, 55, 15, 6); c.fillRect(18, 80, 12, 12); c.fillRect(82, 80, 12, 12)
                                }
                            }
                        }
                        Text { y: parent.tileTop + parent.iconSize + parent.labelGap; width: parent.width - 20; anchors.horizontalCenter: parent.horizontalCenter; text: oem ? qsTranslate("Sailplay", "Return to car") : nowPlaying ? qsTranslate("Sailplay", "Now Playing") : carSettings ? qsTranslate("Sailplay", "Settings") : entry ? entry.name : ""; horizontalAlignment: Text.AlignHCenter; elide: Text.ElideRight; font.pixelSize: parent.labelSize; color: carPalette.text }
                        MouseArea {
                            id: appTouch; anchors.fill: parent
                            objectName: nowPlaying ? "nowPlayingButton" : carSettings ? "carSettingsButton" : ""
                            onClicked: {
                                if (oem) {
                                    carController.returnToCar()

                                } else if (nowPlaying) carController.openMusic()
                                else if (carSettings) root.settingsOpen = true
                                else carController.tileClicked(appIndex)
                            }
                        }
                    }
                }
            }
        }
    }
    Item {
        id: dashboard
        objectName: "dashboard"
        visible: carController.dashboardActive || carController.musicActive
        x: safeArea.contentX; width: safeArea.contentW; height: safeArea.contentH
        // Horizontal design units scale with width; vertical spacing follows height.
        property real verticalGap: height * 16 / 720
        property bool draggingSplit: false
        property real dragSplitRatio: carController.dashboardSplitRatio
        property real activeSplitRatio: draggingSplit ? dragSplitRatio : carController.dashboardSplitRatio
        readonly property bool mapOnRight: carController.dashboardMapOnRight
        property real mapWidth: Math.max(220, Math.min(width - 48 - 220, (width - 48) * activeSplitRatio))
        readonly property real sideWidth: Math.max(220, width - mapWidth - 48)
        readonly property real mapX: mapOnRight ? (sideWidth + 32) : 16
        readonly property real sideX: mapOnRight ? 16 : (mapWidth + 32)
        DashboardInfoCard {
            id: dashboardInfoCard
            objectName: "dashboardInfoCard"
            visible: !carController.musicActive
            x: parent.sideX; y: parent.verticalGap
            width: parent.sideWidth
            height: (parent.height - 3 * parent.verticalGap) * 0.27
            provider: carController.dashboardNavigationTemplate ? carController.navigation : null
            palette: carPalette
        }
        Rectangle {
            objectName: "dashboardMapCard"
            visible: !carController.musicActive
            x: parent.mapX; y: parent.verticalGap; width: parent.mapWidth; height: parent.height - 2 * parent.verticalGap
            radius: 22; color: carPalette.surface; clip: true
            Text { anchors.centerIn: parent; width: parent.width - 40; wrapMode: Text.WordWrap
                horizontalAlignment: Text.AlignHCenter; color: carPalette.secondary; font.pixelSize: 26
                visible: !carController.dashboardMapApp
                text: qsTranslate("Sailplay", "Install a map app with Sailplay SDK support") }
            NavigationCard {
                anchors.fill: parent
                anchors.margins: 10
                radius: 14
                visible: carController.dashboardNavigationTemplate
                provider: carController.navigation
                palette: carPalette
                compact: true
                onActivated: carController.dockClicked(carController.dashboardMapApp)
            }
            MouseArea {
                anchors.fill: parent
                enabled: !!carController.dashboardMapApp && !carController.dashboardNavigationTemplate
                onClicked: carController.dockClicked(carController.dashboardMapApp)
            }
        }
        Item {
            id: dashboardSplitHandle
            objectName: "dashboardSplitHandle"
            visible: !carController.musicActive && dashboard.width >= 520
            x: (dashboard.mapOnRight ? dashboard.sideWidth : dashboard.mapWidth) + 16 - 10
            y: dashboard.verticalGap
            width: 36
            height: dashboard.height - 2 * dashboard.verticalGap
            z: 20
            Rectangle {
                anchors.centerIn: parent
                width: dashboard.draggingSplit ? 8 : 5
                height: Math.min(120, parent.height * 0.28)
                radius: width / 2
                color: dashboard.draggingSplit ? carPalette.highlightColor : carPalette.text
                opacity: dashboard.draggingSplit ? 0.9 : 0.28
            }
            MouseArea {
                anchors.fill: parent
                property real startX: 0
                property real startMapW: 0
                onPressed: {
                    startX = mapToItem(dashboard, mouse.x, mouse.y).x
                    startMapW = dashboard.mapWidth
                    dashboard.dragSplitRatio = carController.dashboardSplitRatio
                    dashboard.draggingSplit = true
                }
                onPositionChanged: {
                    if (!dashboard.draggingSplit) return
                    var curX = mapToItem(dashboard, mouse.x, mouse.y).x
                    var avail = Math.max(1, dashboard.width - 48)
                    var delta = dashboard.mapOnRight ? (startX - curX) : (curX - startX)
                    var nextRatio = (startMapW + delta) / avail
                    dashboard.dragSplitRatio = Math.max(0.35, Math.min(0.78, nextRatio))
                }
                onReleased: {
                    if (!dashboard.draggingSplit) return
                    dashboard.draggingSplit = false
                    carController.setDashboardSplitRatio(dashboard.dragSplitRatio)
                }
                onCanceled: dashboard.draggingSplit = false
            }
        }
        Rectangle {
            id: musicCard
            objectName: "musicCard"
            x: carController.musicActive ? 16 : parent.sideX
            y: carController.musicActive ? parent.verticalGap : dashboardInfoCard.y + dashboardInfoCard.height + parent.verticalGap
            width: carController.musicActive ? parent.width - 32 : parent.sideWidth
            height: parent.height - y - parent.verticalGap
            radius: 22; color: carPalette.surface
            property var player: lockscreenMusic.localController
            readonly property bool showLyrics: carController.showMusicLyrics
            readonly property bool splitMusic: carController.musicActive && width > 1000
            readonly property real splitRightX: width * .52
            readonly property real splitRightW: Math.max(0, width - splitRightX - 32)
            readonly property real splitRightTop: Math.max(musicQueueButton.y + musicQueueButton.height,
                musicBrowseButton.y + musicBrowseButton.height) + 20
            readonly property real splitRightH: Math.max(0, height - splitRightTop - 28)
            // Very wide screens (3:1) leave an empty band between the controls and
            // the height-limited artwork: show the lyrics there, large, instead
            // of four small lines under the artwork.
            readonly property real wideArtSize: Math.max(0, Math.min(splitRightW, splitRightH, width * .18))
            readonly property real wideLyricsW: width - 16 - wideArtSize - 32 - splitRightX
            readonly property bool wideLyrics: splitMusic && showLyrics && wideLyricsW >= 420
            readonly property real splitLyricsH: showLyrics && !wideLyrics ? Math.min(180, splitRightH * 0.36) : 0
            readonly property real splitArtSize: wideLyrics ? wideArtSize : Math.max(0, Math.min(splitRightW,
                showLyrics ? splitRightH - splitLyricsH - 16 : splitRightH))
            readonly property real splitBottomY: showLyrics
                ? height - 28
                : fullScreenArtwork.y + fullScreenArtwork.height
            readonly property real splitProgressGap: 28
            readonly property real centeredBodyTop: carController.musicActive ? 120 : 20
            readonly property bool showProgress: !lockscreenMusic.idleCard
            property bool queueOpen: false
            readonly property bool queueSupported: carController.musicActive && !!musicCard.player
                && !!musicCard.player.currentService && carController.playerQueueSupported(musicCard.player.currentService)
            property string artworkKey: player ? String(player.metaData.artUrl || player.metaData.url || "") : ""
            property url artwork: ""
            onArtworkKeyChanged: refreshArtwork()
            function refreshArtwork() {
                artwork = player ? carController.artworkSource(player.metaData.artUrl || "", player.metaData.url || "") : ""
            }
            Connections {
                target: carController
                onArtworkAvailable: if (key === musicCard.artworkKey) musicCard.artwork = localUrl
                onCurrentAppChanged: if(!carController.musicActive) { musicCard.queueOpen = false; lockscreenMusic.playerMenuOpen = false }
            }
            function openMusic() {
                carController.openMusic()
            }
            function buttonColor(pressed) {
                if (pressed) return carPalette.ambience ? Qt.rgba(carPalette.highlightColor.r, carPalette.highlightColor.g, carPalette.highlightColor.b, 0.35) : carPalette.pressed
                return carPalette.ambience ? Qt.rgba(carPalette.highlightBackgroundColor.r, carPalette.highlightBackgroundColor.g, carPalette.highlightBackgroundColor.b, 0.55) : carPalette.button
            }
            Item {
                id: musicMainView
                anchors.fill: parent
                visible: !playerQueue.visible
            MouseArea { anchors.fill: parent; onClicked: musicCard.openMusic() }
            Rectangle {
                id: musicQueueButton
                objectName: "musicQueueButton"
                anchors.right:parent.right;anchors.rightMargin:carController.musicContentAvailable ? 216 : 16
                y:16;z:5;width:184;height:88;radius:14;color:musicCard.buttonColor(queueButtonTouch.pressed)
                visible:musicCard.queueSupported
                Text {anchors.centerIn:parent;text:qsTranslate("Sailplay","Queue");font.pixelSize:28;color:queueButtonTouch.pressed ? carPalette.highlightColor : carPalette.text}
                MouseArea {id:queueButtonTouch;anchors.fill:parent;onClicked:musicCard.queueOpen=true}
            }
            Rectangle {
                id: musicBrowseButton
                objectName: "musicBrowseButton"
                anchors.right: parent.right; anchors.rightMargin: 16; y: 16; z: 5
                width: 184; height: 88; radius: 14; color: musicCard.buttonColor(browseButtonTouch.pressed)
                visible: carController.musicActive && carController.musicContentAvailable
                Text { anchors.centerIn: parent; text: qsTranslate("Sailplay", "Browse"); font.pixelSize: 28; color: browseButtonTouch.pressed ? carPalette.highlightColor : carPalette.text }
                MouseArea { id: browseButtonTouch; anchors.fill: parent; onClicked: carController.browseMusic() }
            }
            MouseArea {
                objectName: "playerMenuBackdrop"
                anchors.fill: parent
                z: 19
                visible: lockscreenMusic.playerMenuOpen
                onClicked: lockscreenMusic.playerMenuOpen = false
            }
            Item {
                id: musicPlayerToolbar
                x: 16; y: 16; height: 88; z: 20
                width: Math.max(0, Math.min(560, (musicQueueButton.visible ? musicQueueButton.x
                    : musicBrowseButton.visible ? musicBrowseButton.x : musicCard.width) - 32))
            }
            MusicPlayer {
                id: lockscreenMusic
                objectName: "musicControls"
                compact: !carController.musicActive
                centered: !musicCard.splitMusic && !musicCard.showLyrics
                hideCover: musicCard.splitMusic
                playerSelectorHost: !compact ? musicPlayerToolbar : null
                availableHeight: Math.max(0, parent.height - musicCard.centeredBodyTop - 28
                    - (musicCard.showProgress ? musicProgress.height + 4 : 0))
                width: musicCard.splitMusic ? Math.max(0, Math.min(820, Math.min(fullScreenArtwork.x, musicCard.splitRightX) - 48))
                    : centered ? Math.max(0, Math.min(870, parent.width - (compact ? 32 : 64)))
                    : parent.width - 64
                x: centered || compact ? (parent.width - width) / 2 : 32
                y: musicCard.splitMusic
                    ? Math.max(musicCard.splitRightTop,
                        musicCard.splitRightTop + Math.max(0,
                            musicCard.splitBottomY - musicCard.splitRightTop - height
                            - (musicCard.showProgress ? musicProgress.height + musicCard.splitProgressGap : 0)) * 0.55)
                    : centered ? musicCard.centeredBodyTop + Math.max(0, (availableHeight - height) / 2)
                    : compact ? 20 : 112
                albumArtSource: musicCard.artwork
                onClicked: musicCard.openMusic()
                onSeekRelative: {
                    if (!musicProgress.player || !musicProgress.player.canSeek || musicProgress.durationSeconds <= 0) return
                    var target = Math.max(0, Math.min(musicProgress.durationSeconds, musicProgress.positionSeconds + deltaSeconds))
                    carController.seekPlayer(musicProgress.player.currentService, musicProgress.player.metaData.trackId, target)
                    musicProgress.applyPosition(target)
                }
            }
            Item {
                id: musicProgress
                objectName: "musicProgress"
                z: 2
                x: lockscreenMusic.x; width: lockscreenMusic.width
                height: musicCard.showLyrics ? (carController.musicActive ? 104 : 72) : (carController.musicActive ? 100 : 88)
                y: musicCard.splitMusic
                    ? lockscreenMusic.y + lockscreenMusic.height + musicCard.splitProgressGap
                    : lockscreenMusic.y + lockscreenMusic.height + 4
                visible: lockscreenMusic.visible && musicCard.showProgress
                property var player: lockscreenMusic.localController
                // Amber metadata duration is milliseconds; queried MPRIS Position is microseconds.
                property bool nativeSystemTrack: !!player && carController.playerTrackId(player.metaData.trackId).indexOf("/com/jolla/mediaplayer/track/") === 0
                // The stock AudioPlayer publishes Grilo's seconds as Amber
                // milliseconds for its own queue. Other providers use ms.
                property real durationSeconds: player ? Math.max(0, Number(player.metaData.duration || 0) / (nativeSystemTrack ? 1 : 1000)) : 0
                property real positionSeconds: 0
                property real sampledPosition: 0
                property double sampledAt: 0
                property bool sampledPlaying: false
                property real sampledRate: 1
                property string trackKey: player ? [player.currentService || "", carController.playerTrackId(player.metaData.trackId),
                    player.metaData.url || "", player.metaData.title || ""].join("|") : ""
                onTrackKeyChanged: {
                    seekTrackKey = ""
                    sampledAt = 0
                    sampledPosition = 0
                    positionSeconds = 0
                    refresh()
                }
                property var seekTrackId
                property string seekTrackKey
                function timeText(seconds) {
                    var n = Math.max(0, Math.floor(seconds))
                    var minutes = Math.floor(n / 60)
                    return minutes + ":" + (n % 60 < 10 ? "0" : "") + (n % 60)
                }
                function refresh() {
                    if (player && player.currentService)
                        carController.requestPlayerPosition(player.currentService, trackKey)
                    else positionSeconds = 0
                }
                function applyPosition(seconds) {
                    sampledPosition = Math.max(0, seconds)
                    sampledAt = Date.now()
                    sampledPlaying = lockscreenMusic.playing
                    sampledRate = player && player.rate > 0 ? player.rate : 1
                    advance()
                }
                function advance() {
                    var elapsed = sampledAt && sampledPlaying ? Math.max(0, Date.now() - sampledAt) / 1000 : 0
                    positionSeconds = Math.max(0, sampledPosition + elapsed * sampledRate)
                    if (durationSeconds > 0) positionSeconds = Math.min(durationSeconds, positionSeconds)
                    if (!seekSlider.pressed)
                        seekSlider.value = Math.min(durationSeconds || positionSeconds, positionSeconds)
                }
                Timer {
                    interval: 5000; repeat: true; triggeredOnStart: true
                    running: musicProgress.visible && !!musicProgress.player
                    onTriggered: musicProgress.refresh()
                }
                Timer {
                    interval: 200; repeat: true
                    running: musicProgress.visible && lockscreenMusic.playing && musicProgress.sampledAt > 0
                    onTriggered: musicProgress.advance()
                }
                Connections {
                    target: musicProgress.player
                    onPlaybackStatusChanged: {
                        musicProgress.advance()
                        musicProgress.applyPosition(musicProgress.positionSeconds)
                        musicProgress.refresh()
                    }
                    onSeeked: musicProgress.refresh()
                    onRateChanged: { musicProgress.advance(); musicProgress.applyPosition(musicProgress.positionSeconds); musicProgress.refresh() }
                }
                Connections {
                    target: carController
                    onPlayerPositionAvailable: {
                        if (musicProgress.player && service === musicProgress.player.currentService
                                && trackKey === musicProgress.trackKey)
                            musicProgress.applyPosition(seconds)
                    }
                }
                readonly property bool showSkipButtons: carController.musicActive && width >= 360
                readonly property real skipSlotW: width / 5
                readonly property real skipSize: showSkipButtons ? Math.min(68, skipSlotW - 16) : 0
                readonly property real sliderInset: showSkipButtons ? (skipSlotW + skipSize) / 2 + 4 : 0
                Rectangle {
                    objectName: "seekBack15Button"
                    visible: musicProgress.showSkipButtons
                    x: (musicProgress.skipSlotW - width) / 2
                    anchors.verticalCenter: seekSlider.verticalCenter
                    width: musicProgress.skipSize; height: musicProgress.skipSize; radius: 18
                    color: carPalette.ambience
                        ? (seekBack15Touch.pressed ? Qt.rgba(carPalette.highlightColor.r, carPalette.highlightColor.g, carPalette.highlightColor.b, 0.35)
                            : Qt.rgba(carPalette.highlightBackgroundColor.r, carPalette.highlightBackgroundColor.g, carPalette.highlightBackgroundColor.b, 0.45))
                        : (seekBack15Touch.pressed ? carPalette.pressed : carPalette.button)
                    enabled: seekSlider.enabled && !lockscreenMusic.liveStream
                    opacity: enabled ? 1 : 0.35
                    Canvas {
                        anchors.centerIn: parent; width: 42; height: 42
                        property color ink: seekBack15Touch.pressed ? carPalette.highlightColor : carPalette.text
                        onInkChanged: requestPaint()
                        onPaint: {
                            var c = getContext("2d")
                            c.clearRect(0, 0, width, height)
                            c.save(); c.scale(width / 42, height / 42)
                            c.strokeStyle = ink; c.lineWidth = 2.8; c.lineCap = "round"; c.lineJoin = "round"
                            c.beginPath(); c.arc(21, 22, 14, -Math.PI * 0.55, Math.PI * 1.15, false); c.stroke()
                            c.beginPath(); c.moveTo(15, 4); c.lineTo(19, 8.5); c.lineTo(14.5, 13); c.stroke()
                            c.restore()
                        }
                        Text {
                            anchors.centerIn: parent; anchors.verticalCenterOffset: 2
                            text: "15"; color: seekBack15Touch.pressed ? carPalette.highlightColor : carPalette.text
                            font.pixelSize: 15; font.bold: true
                        }
                    }
                    MouseArea {
                        id: seekBack15Touch
                        anchors.fill: parent
                        onClicked: lockscreenMusic.seekOffsetSeconds(-15)
                    }
                }
                Rectangle {
                    objectName: "seekForward15Button"
                    visible: musicProgress.showSkipButtons
                    x: parent.width - (musicProgress.skipSlotW + width) / 2
                    anchors.verticalCenter: seekSlider.verticalCenter
                    width: musicProgress.skipSize; height: musicProgress.skipSize; radius: 18
                    color: carPalette.ambience
                        ? (seekFwd15Touch.pressed ? Qt.rgba(carPalette.highlightColor.r, carPalette.highlightColor.g, carPalette.highlightColor.b, 0.35)
                            : Qt.rgba(carPalette.highlightBackgroundColor.r, carPalette.highlightBackgroundColor.g, carPalette.highlightBackgroundColor.b, 0.45))
                        : (seekFwd15Touch.pressed ? carPalette.pressed : carPalette.button)
                    enabled: seekSlider.enabled && !lockscreenMusic.liveStream
                    opacity: enabled ? 1 : 0.35
                    Canvas {
                        anchors.centerIn: parent; width: 42; height: 42
                        property color ink: seekFwd15Touch.pressed ? carPalette.highlightColor : carPalette.text
                        onInkChanged: requestPaint()
                        onPaint: {
                            var c = getContext("2d")
                            c.clearRect(0, 0, width, height)
                            c.save(); c.scale(width / 42, height / 42)
                            c.strokeStyle = ink; c.lineWidth = 2.8; c.lineCap = "round"; c.lineJoin = "round"
                            c.beginPath(); c.arc(21, 22, 14, -Math.PI * 0.45, Math.PI * 0.85, true); c.stroke()
                            c.beginPath(); c.moveTo(27, 4); c.lineTo(23, 8.5); c.lineTo(27.5, 13); c.stroke()
                            c.restore()
                        }
                        Text {
                            anchors.centerIn: parent; anchors.verticalCenterOffset: 2
                            text: "15"; color: seekFwd15Touch.pressed ? carPalette.highlightColor : carPalette.text
                            font.pixelSize: 15; font.bold: true
                        }
                    }
                    MouseArea {
                        id: seekFwd15Touch
                        anchors.fill: parent
                        onClicked: lockscreenMusic.seekOffsetSeconds(15)
                    }
                }
                Silica.Slider {
                    id: seekSlider
                    x: musicProgress.sliderInset
                    leftMargin: 8
                    rightMargin: 8
                    Binding { target: seekSlider; property: "color"; when: carPalette.flatSeekBar; value: "transparent" }
                    Binding { target: seekSlider; property: "highlightColor"; when: !carPalette.flatSeekBar; value: carPalette.highlightColor }
                    Binding { target: seekSlider; property: "color"; when: !carPalette.flatSeekBar; value: carPalette.highlightColor }
                    Binding { target: seekSlider; property: "backgroundColor"; when: carPalette.flatSeekBar; value: "transparent" }
                    Binding { target: seekSlider; property: "highlightColor"; when: carPalette.flatSeekBar; value: "transparent" }
                    Binding { target: seekSlider; property: "backgroundGlowColor"; when: carPalette.flatSeekBar; value: "transparent" }
                    Item {
                        anchors.fill: parent; z: 3; visible: carPalette.flatSeekBar
                        opacity: seekSlider.enabled ? 1 : 0.5
                        Rectangle {
                            id: dayTrack
                            x: seekSlider.leftMargin; y: parent.height / 2 - 2
                            width: Math.max(0, parent.width - seekSlider.leftMargin - seekSlider.rightMargin)
                            height: 4; radius: 2; color: carPalette.disabled
                            property real progress: Math.max(0, Math.min(1, (seekSlider.value - seekSlider.minimumValue) / Math.max(1, seekSlider.maximumValue - seekSlider.minimumValue)))
                            Rectangle { width: parent.width * parent.progress; height: parent.height; radius: 2; color: carPalette.highlightColor }
                            Rectangle { x: parent.width * parent.progress - width / 2; y: (parent.height - height) / 2; width: 14; height: 14; radius: 7; color: carPalette.highlightColor }
                        }
                    }
                    width: Math.max(0, parent.width - 2 * musicProgress.sliderInset)
                    height: musicProgress.showSkipButtons ? musicProgress.skipSize : (carController.musicActive && musicCard.showLyrics ? 72 : 56)
                    minimumValue: 0; maximumValue: Math.max(1, musicProgress.durationSeconds)
                    stepSize: 1
                    enabled: !!musicProgress.player && musicProgress.player.canSeek && musicProgress.durationSeconds > 0
                    onPressedChanged: {
                        if (!musicProgress.player) return
                        if (pressed) {
                            musicProgress.seekTrackId = musicProgress.player.metaData.trackId
                            musicProgress.seekTrackKey = musicProgress.trackKey
                        } else if (enabled && musicProgress.seekTrackKey && musicProgress.seekTrackKey === musicProgress.trackKey) {
                            carController.seekPlayer(musicProgress.player.currentService, musicProgress.seekTrackId, value)
                            musicProgress.applyPosition(value)
                        } else {
                            musicProgress.advance()
                            musicProgress.refresh()
                        }
                    }
                }
                Text {
                    x: musicProgress.sliderInset + 8; y: seekSlider.height + (musicCard.showLyrics && carController.musicActive ? 4 : 2)
                    color: carPalette.secondary; font.pixelSize: 24
                    text: musicProgress.timeText(seekSlider.pressed ? seekSlider.value : musicProgress.positionSeconds)
                }
                Text {
                    anchors.right: parent.right; anchors.rightMargin: musicProgress.sliderInset + 8
                    y: seekSlider.height + (musicCard.showLyrics && carController.musicActive ? 4 : 2)
                    color: carPalette.secondary; font.pixelSize: 24
                    text: musicProgress.durationSeconds > 0 ? musicProgress.timeText(musicProgress.durationSeconds) : "--:--"
                }
            }
            Rectangle {
                id: fullScreenArtwork
                objectName: "fullScreenMusicArtwork"
                visible: musicCard.splitMusic && lockscreenMusic.visible && musicCard.splitArtSize > 0
                width: musicCard.splitArtSize
                height: width
                x: musicCard.width - 16 - width
                y: musicCard.showLyrics && !musicCard.wideLyrics
                    ? musicCard.splitRightTop
                    : musicCard.splitRightTop + Math.max(0, (musicCard.splitRightH - height) / 2)
                radius: 20
                color: lockscreenMusic.idleCard || !musicCard.artwork ? carPalette.button : "transparent"
                Image {
                    anchors.fill: parent
                    source: lockscreenMusic.idleCard || !lockscreenMusic.localCurrent ? "" : musicCard.artwork
                    fillMode: Image.PreserveAspectFit
                }
                Text {
                    anchors.centerIn: parent
                    text: "♫"
                    color: carPalette.secondary
                    font.pixelSize: Math.max(1, parent.width * .36)
                    visible: lockscreenMusic.idleCard || !musicCard.artwork
                }
                Rectangle {
                    visible: lockscreenMusic.liveStream
                    anchors.top: parent.top; anchors.right: parent.right; anchors.margins: 10
                    width: splitLiveLabel.implicitWidth + 16; height: 28; radius: 8
                    color: "#d93025"
                    Text {
                        id: splitLiveLabel
                        anchors.centerIn: parent
                        text: "LIVE"
                        color: "#ffffff"
                        font.pixelSize: 16; font.bold: true
                    }
                }
            }
            Loader {
                active: musicCard.showLyrics
                objectName: "musicLyricsLoader"
                x: musicCard.wideLyrics ? musicCard.splitRightX
                    : musicCard.splitMusic ? fullScreenArtwork.x : lockscreenMusic.x
                width: musicCard.wideLyrics ? musicCard.wideLyricsW
                    : musicCard.splitMusic ? fullScreenArtwork.width : lockscreenMusic.width
                y: musicCard.wideLyrics ? musicCard.splitRightTop
                    : musicCard.splitMusic ? fullScreenArtwork.y + fullScreenArtwork.height + 16
                    : musicProgress.y + musicProgress.height + (carController.musicActive ? 8 : 24)
                height: Math.max(0, musicCard.height - y - 24)
                sourceComponent: LyricsPanel {
                    palette: carPalette
                    player: musicProgress.player
                    positionSeconds: musicProgress.positionSeconds
                    trackKey: musicProgress.trackKey
                    expanded: carController.musicActive && (!musicCard.splitMusic || musicCard.wideLyrics)
                }
            }
            Text {
                anchors.centerIn: parent; width: parent.width - 64; wrapMode: Text.WordWrap
                horizontalAlignment: Text.AlignHCenter; color: carPalette.secondary; font.pixelSize: 26
                visible: !lockscreenMusic.visible
                text: qsTranslate("Sailplay", "No music playing\nStart music on your phone")
            }
            Rectangle {
                anchors.bottom: parent.bottom; anchors.bottomMargin: 20
                anchors.horizontalCenter: parent.horizontalCenter
                width: parent.width - 64; height: 56; radius: 16; color: musicCard.buttonColor(openMusicTouch.pressed)
                visible: !lockscreenMusic.visible
                Text { anchors.centerIn: parent; text: qsTranslate("Sailplay", "Open music app"); font.pixelSize: 24; color: openMusicTouch.pressed ? carPalette.highlightColor : carPalette.text }
                MouseArea { id: openMusicTouch; anchors.fill: parent; onClicked: carController.ensureMusicBackend() }
            }
            }
            PlayerQueue {
                id: playerQueue
                anchors.fill:parent;z:30
                visible:musicCard.queueOpen && musicCard.queueSupported
                palette:carPalette
                playing:lockscreenMusic.playing
                service:musicCard.player ? musicCard.player.currentService : ""
                onClosed:musicCard.queueOpen=false
            }
        }
    }
    ContentPage {
        objectName: "contentPage"
        visible: carController.contentActive
        x: safeArea.contentX + 16; y: 16
        width: safeArea.contentW - 32; height: safeArea.contentH - 32
        provider: carController.content
        palette: carPalette
        player: contentPlayer.available ? contentPlayer : globalNowPlaying
        canReturn: carController.contentActive && (carController.currentApp === carController.lastMusicApp || globalNowPlaying.available)
        onReturnRequested: carController.openMusic()
    }
    QtObject {
        id: globalNowPlaying
        readonly property bool available: !!lockscreenMusic.localController
        readonly property bool playing: lockscreenMusic.playing
        readonly property string title: lockscreenMusic.localController ? String(lockscreenMusic.localController.metaData.title || "") : ""
        readonly property string artist: lockscreenMusic.localController ? String(lockscreenMusic.localController.metaData.contributingArtist || "") : ""
        readonly property bool canGoNext: !!lockscreenMusic.localController && lockscreenMusic.localController.canGoNext
        readonly property bool canGoPrevious: !!lockscreenMusic.localController && lockscreenMusic.localController.canGoPrevious
        function playPause() {
            if (!lockscreenMusic.localController) return
            if (lockscreenMusic.playing) { if (lockscreenMusic.localController.canPause) lockscreenMusic.localController.pause() }
            else lockscreenMusic.resumeMusic()
        }
        function next() { if (canGoNext) lockscreenMusic.localController.next() }
        function previous() { if (canGoPrevious) lockscreenMusic.localController.previous() }
    }
    // The player of the application being browsed, for the transport of its
    // side panel. It stays on that application's player whatever else plays.
    MprisController {
        id: contentMpris
        singleService: true
        onAvailableServicesChanged: contentPlayer.pin()
        onCurrentServiceChanged: if (contentPlayer.service && currentService !== contentPlayer.service) contentPlayer.pin()
    }
    QtObject {
        id: contentPlayer
        property string service: ""
        readonly property bool available: service !== "" && contentMpris.currentService === service
        readonly property bool playing: available && contentMpris.playbackStatus === Mpris.Playing
        readonly property string title: available ? String(contentMpris.metaData.title || "") : ""
        readonly property string artist: available ? String(contentMpris.metaData.contributingArtist || "") : ""
        readonly property bool canGoNext: available && contentMpris.canGoNext
        readonly property bool canGoPrevious: available && contentMpris.canGoPrevious
        function pin() {
            var wanted = carController.contentActive
                ? carController.musicServiceForApp(carController.currentApp, contentMpris.availableServices) : ""
            service = wanted
            if (wanted && contentMpris.currentService !== wanted) contentMpris.currentService = wanted
        }
        function playPause() {
            if (!available) return
            if (playing) { if (contentMpris.canPause) contentMpris.pause() }
            else if (contentMpris.canPlay) contentMpris.play()
        }
        function next() { if (canGoNext) contentMpris.next() }
        function previous() { if (canGoPrevious) contentMpris.previous() }
    }
    Connections { target: carController; onCurrentAppChanged: contentPlayer.pin() }
    NavigationCard {
        visible: carController.navigationActive
        x: safeArea.contentX + 16
        y: 16
        width: safeArea.contentW - 32
        height: safeArea.contentH - 32
        provider: carController.navigation
        palette: carPalette
    }
    Row {
        visible: pages.visible; y: safeArea.contentH - 45; x: safeArea.contentX + (pages.width - width) / 2; spacing: 16
        Repeater {
            model: root.pageCount
            Rectangle {
                width: 12; height: 12; radius: 6; color: index === pages.currentIndex ? carPalette.highlightColor : carPalette.inactiveDot
                Silica.GlassItem {
                    objectName: "pageGlow_" + index
                    visible: index === pages.currentIndex
                    anchors.centerIn: parent; width: 44; height: 44
                    color: carPalette.highlightColor; backgroundColor: carPalette.glowBackgroundColor; falloffRadius: 0.2; radius: 0.2; cache: false
                }
                MouseArea { anchors.fill: parent; anchors.margins: -12; onClicked: pages.goToPage(index) }
            }
        }
    }
    Rectangle {
        visible: root.notice !== ""
        x: safeArea.contentX + 180; y: safeArea.contentH - 132
        width: Math.max(200, safeArea.contentW - 360); height: 66; radius: 16; color: carPalette.notice
        Text { anchors.centerIn: parent; text: root.notice; color: carPalette.text; font.pixelSize: 28 }
    }
    CarSettingsPanel {
        visible: root.settingsOpen && carController.currentApp === "" && !carController.dashboardActive && !carController.musicActive
        x: safeArea.contentX + 16
        y: 16
        width: safeArea.contentW - 32
        height: safeArea.contentH - 32
        palette: carPalette
        onClosed: root.settingsOpen = false
    }
    Loader {
        id: callBannerLoader
        anchors.fill: parent
        z: 200
        source: "IncomingCallBanner.qml"
    }
    FocusNavigator {
        id: focusNav
        scopeItem: safeArea
        dockItem: dock
        callBannerRoot: callBannerLoader.item
        keyHost: root
        palette: carPalette
        pagesView: pages
        settingsOpen: root.settingsOpen
        queueOpen: musicCard.queueOpen
        onHomeRequested: {
            if (root.settingsOpen) { root.settingsOpen = false; return }
            if (musicCard.queueOpen) { musicCard.queueOpen = false; return }
            carController.homeClicked()
        }
        onBackRequested: {
            if (lockscreenMusic.playerMenuOpen) { lockscreenMusic.playerMenuOpen = false; return }
            if (musicCard.queueOpen) { musicCard.queueOpen = false; return }
            if (root.settingsOpen) { root.settingsOpen = false; return }
            if (carController.musicActive || carController.contentActive
                    || carController.navigationActive || carController.currentApp !== "") {
                carController.homeClicked()
            }
        }
    }
    Connections {
        target: carController
        onCurrentAppChanged: focusNav.scheduleRefresh()
        onDashboardActiveChanged: focusNav.scheduleRefresh()
        onMusicActiveChanged: focusNav.scheduleRefresh()
    }
    }
    }
}
