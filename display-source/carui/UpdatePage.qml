import QtQuick 2.0
import Sailfish.Silica 1.0

Page {
    id: updatePage
    objectName: "sailplayUpdatePage"
    allowedOrientations: Orientation.All

    property string version: ""
    property string currentVersion: ""
    property string releaseNotes: ""
    property string downloadUrl: ""
    property string downloadName: ""
    property string releaseUrl: ""

    SilicaFlickable {
        anchors.fill: parent
        contentHeight: content.height + Theme.paddingLarge

        Column {
            id: content
            width: updatePage.width
            spacing: Theme.paddingMedium

            PageHeader { title: qsTranslate("Sailplay", "Update available") }

            DetailItem {
                label: qsTranslate("Sailplay", "New version")
                value: updatePage.version
            }

            DetailItem {
                visible: updatePage.currentVersion.length > 0
                label: qsTranslate("Sailplay", "Current version")
                value: updatePage.currentVersion
            }

            SectionHeader { text: qsTranslate("Sailplay", "Release notes") }

            Label {
                x: Theme.horizontalPageMargin
                width: parent.width - 2 * x
                wrapMode: Text.WordWrap
                font.pixelSize: Theme.fontSizeSmall
                color: Theme.primaryColor
                text: updatePage.releaseNotes.length > 0
                    ? updatePage.releaseNotes
                    : qsTranslate("Sailplay", "No release notes provided.")
            }

            SectionHeader { text: qsTranslate("Sailplay", "Download") }

            Label {
                x: Theme.horizontalPageMargin
                width: parent.width - 2 * x
                wrapMode: Text.WrapAnywhere
                font.pixelSize: Theme.fontSizeSmall
                color: Theme.highlightColor
                text: updatePage.downloadUrl
                MouseArea {
                    anchors.fill: parent
                    onClicked: {
                        if (updatePage.downloadUrl.length > 0)
                            Qt.openUrlExternally(updatePage.downloadUrl)
                    }
                }
            }

            Button {
                anchors.horizontalCenter: parent.horizontalCenter
                text: updatePage.downloadName.length > 0
                    ? qsTranslate("Sailplay", "Download in browser")
                    : qsTranslate("Sailplay", "Open in browser")
                onClicked: {
                    if (updatePage.downloadUrl.length > 0)
                        Qt.openUrlExternally(updatePage.downloadUrl)
                }
            }

            Button {
                visible: updatePage.releaseUrl.length > 0 && updatePage.releaseUrl !== updatePage.downloadUrl
                anchors.horizontalCenter: parent.horizontalCenter
                text: qsTranslate("Sailplay", "View release page")
                onClicked: Qt.openUrlExternally(updatePage.releaseUrl)
            }
        }

        VerticalScrollDecorator {}
    }
}
