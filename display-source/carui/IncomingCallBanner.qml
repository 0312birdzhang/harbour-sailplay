import QtQuick 2.0
import Sailfish.Silica 1.0 as Silica
import org.nemomobile.voicecall 1.0

Item {
    id: bannerRoot
    objectName: "incomingCallBannerRoot"
    CarPalette { id: carPalette }

    property var activeCall: null
    property string callerName: ""
    property string callerNumber: ""
    property int lookupAttempts: 0
    property string callerText: callerName || callerNumber || qsTranslate("Sailplay", "Unknown caller")
    property int callStatus: VoiceCall.STATUS_NULL
    readonly property bool isIncoming: callStatus === VoiceCall.STATUS_INCOMING || callStatus === VoiceCall.STATUS_WAITING
    readonly property bool hasCall: activeCall !== null && callStatus !== VoiceCall.STATUS_NULL && callStatus !== VoiceCall.STATUS_DISCONNECTED
    readonly property bool showBanner: hasCall && (isIncoming || carController.currentApp !== "sailplay-phone")

    VoiceCallManager {
        id: callManager
    }

    Connections {
        target: callManager.voiceCalls
        onCountChanged: bannerRoot.refreshCall()
    }

    Timer {
        id: callRefreshTimer
        interval: 500
        repeat: true
        running: callManager.voiceCalls.count > 0 || bannerRoot.hasCall
        onTriggered: bannerRoot.refreshCall()
    }

    function refreshCall() {
        var incoming = null
        var ongoing = null
        var count = callManager.voiceCalls ? callManager.voiceCalls.count : 0
        for (var i = 0; i < count; ++i) {
            var c = callManager.voiceCalls.instance(i)
            if (!c) continue
            if (c.status === VoiceCall.STATUS_INCOMING || c.status === VoiceCall.STATUS_WAITING) {
                incoming = c
                break
            }
            if (c.status !== VoiceCall.STATUS_NULL && c.status !== VoiceCall.STATUS_DISCONNECTED) {
                ongoing = c
            }
        }
        var chosen = incoming || ongoing
        activeCall = chosen
        if (chosen) {
            callStatus = chosen.status
            var num = chosen.lineId || ""
            if (num !== callerNumber) {
                callerNumber = num
                callerName = ""
                lookupAttempts = 0
            }
            if (num && !callerName && lookupAttempts < 8) {
                lookupAttempts += 1
                var resolved = carController.lookupContactName(num)
                if (resolved) callerName = resolved
            }
        } else {
            callStatus = VoiceCall.STATUS_NULL
            callerNumber = ""
            callerName = ""
            lookupAttempts = 0
        }
    }

    function statusLabel() {
        if (callStatus === VoiceCall.STATUS_INCOMING || callStatus === VoiceCall.STATUS_WAITING)
            return qsTranslate("Sailplay", "Incoming call")
        if (callStatus === VoiceCall.STATUS_DIALING || callStatus === VoiceCall.STATUS_ALERTING)
            return qsTranslate("Sailplay", "Dialing…")
        if (callStatus === VoiceCall.STATUS_HELD)
            return qsTranslate("Sailplay", "On hold")
        return qsTranslate("Sailplay", "In call")
    }

    Connections {
        target: carController
        onPhoneKeyPressed: {
            bannerRoot.refreshCall()
            if (action === "PhoneButton") {
                if (bannerRoot.activeCall && bannerRoot.isIncoming) {
                    bannerRoot.activeCall.answer()
                } else {
                    carController.dockClicked("sailplay-phone")
                }
            } else if (action === "PhoneHangup") {
                if (bannerRoot.activeCall) {
                    bannerRoot.activeCall.hangup()
                }
            } else if (action === "PhoneMute") {
                callManager.setMuteMicrophone(!callManager.isMicrophoneMuted)
            }
        }
    }

    Component.onCompleted: refreshCall()

    Rectangle {
        id: bannerCard
        objectName: "incomingCallBanner"
        visible: bannerRoot.showBanner
        readonly property real leftMargin: 156
        readonly property real availWidth: Math.max(320, bannerRoot.width - leftMargin - 24)
        width: Math.min(760, availWidth)
        height: 112
        x: leftMargin + (availWidth - width) / 2
        y: 20
        radius: 22
        color: carPalette.card
        border.width: 2
        border.color: bannerRoot.isIncoming ? "#2ecc71" : carPalette.highlightColor

        MouseArea {
            anchors.fill: parent
            onClicked: carController.dockClicked("sailplay-phone")
        }

        Row {
            anchors.fill: parent
            anchors.leftMargin: 24
            anchors.rightMargin: 20
            spacing: 16

            Rectangle {
                width: 64; height: 64; radius: 32
                anchors.verticalCenter: parent.verticalCenter
                color: bannerRoot.isIncoming ? "#2ecc71" : carPalette.highlightColor
                Text {
                    anchors.centerIn: parent
                    text: "☎"
                    color: "#ffffff"
                    font.pixelSize: 32
                }
            }

            Column {
                anchors.verticalCenter: parent.verticalCenter
                width: Math.max(120, parent.width - 64 - (bannerRoot.isIncoming ? 268 : 136) - 48)
                spacing: 4
                Text {
                    width: parent.width
                    text: bannerRoot.callerText
                    color: carPalette.text
                    font.pixelSize: 30
                    font.bold: true
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                }
                Text {
                    width: parent.width
                    text: bannerRoot.callerName && bannerRoot.callerNumber
                        ? (bannerRoot.callerNumber + " · " + bannerRoot.statusLabel())
                        : bannerRoot.statusLabel()
                    color: bannerRoot.isIncoming ? "#2ecc71" : carPalette.secondary
                    font.pixelSize: 22
                    elide: Text.ElideRight
                    textFormat: Text.PlainText
                }
            }

            Rectangle {
                objectName: "incomingCallAnswerButton"
                visible: bannerRoot.isIncoming
                width: 116; height: 72; radius: 16
                anchors.verticalCenter: parent.verticalCenter
                color: answerTouch.pressed ? "#27ae60" : "#2ecc71"
                Text {
                    anchors.centerIn: parent
                    text: qsTranslate("Sailplay", "Answer")
                    color: "#ffffff"
                    font.pixelSize: 24
                    font.bold: true
                }
                MouseArea {
                    id: answerTouch
                    anchors.fill: parent
                    onClicked: if (bannerRoot.activeCall) bannerRoot.activeCall.answer()
                }
            }

            Rectangle {
                objectName: "incomingCallHangupButton"
                width: 116; height: 72; radius: 16
                anchors.verticalCenter: parent.verticalCenter
                color: hangupTouch.pressed ? "#c0392b" : "#e74c3c"
                Text {
                    anchors.centerIn: parent
                    text: bannerRoot.isIncoming ? qsTranslate("Sailplay", "Decline") : qsTranslate("Sailplay", "End")
                    color: "#ffffff"
                    font.pixelSize: 24
                    font.bold: true
                }
                MouseArea {
                    id: hangupTouch
                    anchors.fill: parent
                    onClicked: if (bannerRoot.activeCall) bannerRoot.activeCall.hangup()
                }
            }
        }
    }
}
