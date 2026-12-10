import QtQuick 2.0
import Sailfish.Silica 1.0

ComboBox {
    id: picker
    label: qsTranslate("Sailplay", "Projection protocol")
    currentIndex: carController.projectionProtocolIndex
    automaticSelection: false
    enabled: !carController.serviceBusy
    menu: ContextMenu {
        MenuItem { text: qsTranslate("Sailplay", "Automatic"); onClicked: carController.setProjectionProtocol(0) }
        MenuItem { text: "CarPlay"; onClicked: carController.setProjectionProtocol(1) }
        MenuItem { text: "Android Auto"; onClicked: carController.setProjectionProtocol(2) }
    }

    Connections {
        target: carController
        onProjectionProtocolChanged: picker.currentIndex = carController.projectionProtocolIndex
    }
}
