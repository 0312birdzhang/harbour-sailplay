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

    Column {
        anchors.fill: parent
        anchors.margins: 32
        spacing: 28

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
                        height: 108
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
        }

        Rectangle {
            objectName: "carSettingsLyricsRow"
            width: parent.width
            height: 112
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
    }
}
