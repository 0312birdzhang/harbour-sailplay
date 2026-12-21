import QtQuick 2.0
import Sailfish.Silica 1.0 as Silica

Rectangle {
    id: panel
    objectName: "carSettingsPanel"
    property var palette
    signal closed()

    radius: 22
    color: palette.surface
    clip: true

    function buttonColor(pressed, selected) {
        if (pressed) {
            return palette.ambience
                ? Qt.rgba(palette.highlightColor.r, palette.highlightColor.g, palette.highlightColor.b, 0.35)
                : palette.pressed
        }
        if (selected) {
            return Qt.rgba(palette.highlightColor.r, palette.highlightColor.g, palette.highlightColor.b, 0.22)
        }
        return palette.ambience
            ? Qt.rgba(palette.highlightBackgroundColor.r, palette.highlightBackgroundColor.g, palette.highlightBackgroundColor.b, 0.55)
            : palette.button
    }

    function stepThemeTime(daytime, deltaMinutes) {
        var current = daytime ? carController.dayStart : carController.nightStart
        var other = daytime ? carController.nightStart : carController.dayStart
        var parts = String(current || "07:00").split(":")
        var total = ((Number(parts[0]) || 0) * 60 + (Number(parts[1]) || 0) + deltaMinutes + 1440) % 1440
        var h = Math.floor(total / 60)
        var m = total % 60
        var next = (h < 10 ? "0" : "") + h + ":" + (m < 10 ? "0" : "") + m
        if (next === other) {
            total = (total + deltaMinutes + 1440) % 1440
            h = Math.floor(total / 60)
            m = total % 60
            next = (h < 10 ? "0" : "") + h + ":" + (m < 10 ? "0" : "") + m
        }
        carController.setThemeTime(daytime, next)
    }

    Flickable {
        anchors.fill: parent
        anchors.margins: 32
        contentWidth: width
        contentHeight: settingsColumn.height
        clip: true

        Column {
            id: settingsColumn
            width: parent.width
            spacing: 24

            Item {
                width: parent.width
                height: 76
                Text {
                    anchors.left: parent.left
                    anchors.verticalCenter: parent.verticalCenter
                    text: qsTranslate("Sailplay", "Settings")
                    color: palette.text
                    font.pixelSize: 40
                    font.bold: true
                }
                Rectangle {
                    objectName: "carSettingsCloseButton"
                    anchors.right: parent.right
                    anchors.verticalCenter: parent.verticalCenter
                    width: 76; height: 76; radius: 16
                    color: panel.buttonColor(closeTouch.pressed, false)
                    Text {
                        anchors.centerIn: parent
                        text: "✕"
                        color: closeTouch.pressed ? palette.highlightColor : palette.text
                        font.pixelSize: 32
                    }
                    MouseArea {
                        id: closeTouch
                        anchors.fill: parent
                        onClicked: panel.closed()
                    }
                }
            }

            Column {
                width: parent.width
                spacing: 14
                Text {
                    text: qsTranslate("Sailplay", "Theme mode")
                    color: palette.secondary
                    font.pixelSize: 28
                }
                Row {
                    width: parent.width
                    spacing: 16
                    Repeater {
                        model: [
                            qsTranslate("Sailplay", "Headlight linked"),
                            qsTranslate("Sailplay", "Follow phone ambience"),
                            qsTranslate("Sailplay", "Custom")
                        ]
                        Rectangle {
                            objectName: "carSettingsThemeMode_" + index
                            property bool selected: carController.themeMode === index
                            width: (parent.width - 32) / 3
                            height: 100
                            radius: 18
                            color: panel.buttonColor(themeTouch.pressed, selected)
                            border.width: selected ? 3 : 0
                            border.color: palette.highlightColor
                            Text {
                                anchors.centerIn: parent
                                width: parent.width - 24
                                horizontalAlignment: Text.AlignHCenter
                                wrapMode: Text.WordWrap
                                text: modelData
                                color: selected || themeTouch.pressed ? palette.highlightColor : palette.text
                                font.pixelSize: 28
                                font.bold: selected
                            }
                            MouseArea {
                                id: themeTouch
                                anchors.fill: parent
                                onClicked: carController.setThemeMode(index)
                            }
                        }
                    }
                }

                Row {
                    visible: carController.themeMode === 2
                    width: parent.width
                    spacing: 16
                    Repeater {
                        model: [
                            { daytime: true, label: qsTranslate("Sailplay", "Day theme starts"), value: carController.dayStart },
                            { daytime: false, label: qsTranslate("Sailplay", "Night theme starts"), value: carController.nightStart }
                        ]
                        Rectangle {
                            width: (parent.width - 16) / 2
                            height: 100
                            radius: 18
                            color: panel.buttonColor(false, false)
                            Text {
                                anchors.left: parent.left
                                anchors.leftMargin: 24
                                anchors.verticalCenter: parent.verticalCenter
                                width: parent.width - 260
                                elide: Text.ElideRight
                                text: modelData.label
                                color: palette.text
                                font.pixelSize: 26
                            }
                            Row {
                                anchors.right: parent.right
                                anchors.rightMargin: 16
                                anchors.verticalCenter: parent.verticalCenter
                                spacing: 12
                                Rectangle {
                                    width: 64; height: 64; radius: 14
                                    color: panel.buttonColor(minusTouch.pressed, false)
                                    Text { anchors.centerIn: parent; text: "−"; color: palette.text; font.pixelSize: 32; font.bold: true }
                                    MouseArea { id: minusTouch; anchors.fill: parent; onClicked: panel.stepThemeTime(modelData.daytime, -30) }
                                }
                                Text {
                                    width: 92
                                    horizontalAlignment: Text.AlignHCenter
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: modelData.value
                                    color: palette.highlightColor
                                    font.pixelSize: 28
                                    font.bold: true
                                }
                                Rectangle {
                                    width: 64; height: 64; radius: 14
                                    color: panel.buttonColor(plusTouch.pressed, false)
                                    Text { anchors.centerIn: parent; text: "+"; color: palette.text; font.pixelSize: 32; font.bold: true }
                                    MouseArea { id: plusTouch; anchors.fill: parent; onClicked: panel.stepThemeTime(modelData.daytime, 30) }
                                }
                            }
                        }
                    }
                }
            }

            Rectangle {
                objectName: "carSettingsLyricsRow"
                width: parent.width
                height: 104
                radius: 18
                color: panel.buttonColor(lyricsTouch.pressed, false)
                Text {
                    anchors.left: parent.left
                    anchors.leftMargin: 28
                    anchors.verticalCenter: parent.verticalCenter
                    text: qsTranslate("Sailplay", "Show lyrics")
                    color: palette.text
                    font.pixelSize: 30
                }
                Rectangle {
                    anchors.right: parent.right
                    anchors.rightMargin: 28
                    anchors.verticalCenter: parent.verticalCenter
                    width: 104; height: 56; radius: 28
                    color: carController.showMusicLyrics ? palette.highlightColor : palette.disabled
                    Rectangle {
                        width: 44; height: 44; radius: 22
                        anchors.verticalCenter: parent.verticalCenter
                        x: carController.showMusicLyrics ? parent.width - width - 6 : 6
                        color: "#ffffff"
                    }
                }
                MouseArea {
                    id: lyricsTouch
                    anchors.fill: parent
                    onClicked: carController.setShowMusicLyrics(!carController.showMusicLyrics)
                }
            }

            Column {
                visible: carController.projectionResolutions.length > 0
                width: parent.width
                spacing: 14
                Text {
                    text: qsTranslate("Sailplay", "Resolution")
                    color: palette.secondary
                    font.pixelSize: 28
                }
                Row {
                    width: parent.width
                    spacing: 16
                    Repeater {
                        model: carController.projectionResolutions
                        Rectangle {
                            objectName: "carSettingsResolution_" + index
                            property bool selected: carController.resolutionIndex === index
                            width: (parent.width - 16 * Math.max(0, carController.projectionResolutions.length - 1))
                                / Math.max(1, carController.projectionResolutions.length)
                            height: 96
                            radius: 18
                            color: panel.buttonColor(resTouch.pressed, selected)
                            border.width: selected ? 3 : 0
                            border.color: palette.highlightColor
                            Text {
                                anchors.centerIn: parent
                                text: modelData
                                color: selected || resTouch.pressed ? palette.highlightColor : palette.text
                                font.pixelSize: 28
                                font.bold: selected
                            }
                            MouseArea {
                                id: resTouch
                                anchors.fill: parent
                                onClicked: carController.setProjectionSettings(index, carController.projectionFps)
                            }
                        }
                    }
                }
                Text {
                    width: parent.width
                    wrapMode: Text.WordWrap
                    color: palette.secondary
                    font.pixelSize: 22
                    text: carController.projectionResolutions.length > 0
                        ? qsTranslate("Sailplay", "Car display: %1; maximum %2 fps. Lower resolutions reduce encoding load. Reconnect to apply.")
                            .arg(carController.projectionResolutions[0]).arg(carController.maximumFps)
                        : ""
                }
            }

            Column {
                width: parent.width
                spacing: 14
                Text {
                    text: qsTranslate("Sailplay", "Car keyboard size")
                    color: palette.secondary
                    font.pixelSize: 28
                }
                Row {
                    width: parent.width
                    spacing: 16
                    Repeater {
                        model: [-5, 0, 5]
                        Rectangle {
                            objectName: "carSettingsKeyboard_" + index
                            property int step: modelData
                            property bool enabledStep: step === 0
                                || (step < 0 ? carController.keyboardHeightPercent > 25 : carController.keyboardHeightPercent < 80)
                            width: (parent.width - 32) / 3
                            height: 96
                            radius: 18
                            opacity: enabledStep ? 1.0 : 0.4
                            color: panel.buttonColor(keyTouch.pressed && enabledStep, step === 0)
                            Text {
                                anchors.centerIn: parent
                                text: step < 0 ? "−" : step > 0 ? "+"
                                    : (carController.keyboardHeightPercent === 40
                                        ? qsTranslate("Sailplay", "%1 % (default)").arg(carController.keyboardHeightPercent)
                                        : qsTranslate("Sailplay", "%1 %").arg(carController.keyboardHeightPercent))
                                color: step === 0 ? palette.highlightColor : palette.text
                                font.pixelSize: step === 0 ? 28 : 40
                                font.bold: step === 0
                            }
                            MouseArea {
                                id: keyTouch
                                anchors.fill: parent
                                enabled: parent.step !== 0 && parent.enabledStep
                                onClicked: carController.setKeyboardHeightPercent(carController.keyboardHeightPercent + parent.step)
                            }
                        }
                    }
                }
            }
        }
    }
}
