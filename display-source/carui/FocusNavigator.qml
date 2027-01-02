import QtQuick 2.0

Item {
    id: nav
    objectName: "focusNavigator"
    anchors.fill: parent
    z: 500

    property Item scopeItem
    property Item dockItem
    property Item callBannerRoot
    property Item keyHost
    property var palette
    property var pagesView
    property bool settingsOpen: false
    property bool queueOpen: false
    property bool focusActive: false
    property var currentTarget: null

    signal homeRequested()
    signal backRequested()

    property real ringX: 0
    property real ringY: 0
    property real ringW: 0
    property real ringH: 0
    property real ringRadius: 20
    property bool ringVisible: false

    function isMouseArea(item) {
        if (!item) return false
        var name = String(item)
        return name.indexOf("QQuickMouseArea") !== -1
    }

    function isTextInput(item) {
        if (!item) return false
        var name = String(item)
        if (name.indexOf("QQuickTextInput") === -1 && name.indexOf("QQuickTextEdit") === -1) return false
        if (item.readOnly === true) return false
        if (item.activeFocusOnPress === false) return false
        return true
    }

    function isFlickable(item) {
        if (!item) return false
        var name = String(item)
        return name.indexOf("QQuickFlickable") !== -1 || name.indexOf("QQuickListView") !== -1 || name.indexOf("QQuickGridView") !== -1
    }

    function isTrulyVisible(item) {
        var cur = item
        while (cur) {
            if (!cur.visible || cur.opacity <= 0.05) return false
            if (cur === nav.parent) break
            cur = cur.parent
        }
        return true
    }

    function isDescendantOf(item, ancestor) {
        if (!item || !ancestor) return false
        var cur = item
        while (cur) {
            if (cur === ancestor) return true
            cur = cur.parent
        }
        return false
    }

    function visualItemFor(ma) {
        if (!ma) return null
        if (isTextInput(ma)) return ma
        var p = ma.parent
        if (p && p.width > 0 && p.height > 0 && p.width <= nav.width * 0.85 && p.height <= nav.height * 0.85) {
            return p
        }
        return ma
    }

    function mappedRect(item) {
        if (!item || !nav.parent) return { x: 0, y: 0, w: 0, h: 0 }
        var tl = item.mapToItem(nav.parent, 0, 0)
        var br = item.mapToItem(nav.parent, item.width, item.height)
        return {
            x: Math.min(tl.x, br.x),
            y: Math.min(tl.y, br.y),
            w: Math.abs(br.x - tl.x),
            h: Math.abs(br.y - tl.y)
        }
    }

    function shouldSkip(ma) {
        if (!ma || !ma.enabled || !isTrulyVisible(ma)) return true
        if (ma.objectName === "playerMenuBackdrop" || ma.objectName === "navigationDestinationShield") return true
        if (ma.parent && ma.parent.objectName === "dashboardSplitHandle") return true
        // Skip off-screen pages in SlideshowView
        var r = mappedRect(visualItemFor(ma))
        if (r.w < 12 || r.h < 12) return true
        if (r.x + r.w < 4 || r.x > nav.width - 4 || r.y + r.h < 4 || r.y > nav.height - 4) return true
        // Skip full-pane background catch-all MouseAreas (e.g. musicMainView backdrop)
        if (!isTextInput(ma) && scopeItem && r.w > scopeItem.width * 0.72 && r.h > scopeItem.height * 0.72) return true
        return false
    }

    function walkCollect(node, out) {
        if (!node || !node.visible || node.opacity <= 0.05) return
        if (node === nav) return
        if (isMouseArea(node) || isTextInput(node)) {
            if (!shouldSkip(node)) {
                var vis = visualItemFor(node)
                var r = mappedRect(vis)
                out.push({
                    ma: node,
                    vis: vis,
                    isInput: isTextInput(node),
                    x: r.x, y: r.y, w: r.w, h: r.h,
                    cx: r.x + r.w / 2,
                    cy: r.y + r.h / 2,
                    inDock: isDescendantOf(node, dockItem)
                })
            }
            if (isTextInput(node)) return
        }
        var kids = node.children
        if (!kids) return
        for (var i = 0; i < kids.length; ++i) {
            walkCollect(kids[i], out)
        }
    }

    function collectTargets() {
        var raw = []
        if (callBannerRoot && callBannerRoot.visible) {
            walkCollect(callBannerRoot, raw)
        }
        if (scopeItem) {
            walkCollect(scopeItem, raw)
        }
        // Deduplicate targets that cover nearly the same rectangle (keep innermost / last)
        var dedup = []
        for (var i = 0; i < raw.length; ++i) {
            var a = raw[i]
            var dup = false
            for (var j = 0; j < dedup.length; ++j) {
                var b = dedup[j]
                if (Math.abs(a.cx - b.cx) < 12 && Math.abs(a.cy - b.cy) < 12
                        && Math.abs(a.w - b.w) < 20 && Math.abs(a.h - b.h) < 20) {
                    dedup[j] = a
                    dup = true
                    break
                }
            }
            if (!dup) dedup.push(a)
        }
        // Sort: content targets first (top-to-bottom rows, left-to-right), then dock targets (top-to-bottom)
        dedup.sort(function(a, b) {
            if (a.inDock !== b.inDock) return a.inDock ? 1 : -1
            var rowDiff = a.cy - b.cy
            if (Math.abs(rowDiff) > 42) return rowDiff
            return a.cx - b.cx
        })
        return dedup
    }

    function ensureVisible(item) {
        var cur = item ? item.parent : null
        while (cur) {
            if (isFlickable(cur) && cur.contentHeight > cur.height) {
                var pos = item.mapToItem(cur.contentItem, 0, 0)
                if (pos.y < cur.contentY + 16) {
                    cur.contentY = Math.max(0, pos.y - 24)
                } else if (pos.y + item.height > cur.contentY + cur.height - 16) {
                    cur.contentY = Math.min(cur.contentHeight - cur.height, pos.y + item.height - cur.height + 24)
                }
                break
            }
            cur = cur.parent
        }
    }

    function syncRing() {
        if (!focusActive || !currentTarget || shouldSkip(currentTarget)) {
            ringVisible = false
            return
        }
        var vis = visualItemFor(currentTarget)
        var r = mappedRect(vis)
        if (r.w < 8 || r.h < 8) {
            ringVisible = false
            return
        }
        ringX = r.x - 4
        ringY = r.y - 4
        ringW = r.w + 8
        ringH = r.h + 8
        var rad = vis && vis.radius !== undefined ? Number(vis.radius) : 18
        ringRadius = Math.max(12, Math.min(28, rad + 4))
        ringVisible = true
    }

    function selectEntry(entry) {
        if (!entry || !entry.ma) {
            currentTarget = null
            ringVisible = false
            return
        }
        currentTarget = entry.ma
        ensureVisible(entry.vis)
        syncRing()
    }

    function indexOfCurrent(targets) {
        if (!currentTarget) return -1
        for (var i = 0; i < targets.length; ++i) {
            if (targets[i].ma === currentTarget) return i
        }
        return -1
    }

    function stepLinear(delta) {
        var targets = collectTargets()
        if (!targets.length) {
            currentTarget = null
            ringVisible = false
            return
        }
        var idx = indexOfCurrent(targets)
        if (idx < 0) {
            selectEntry(delta >= 0 ? targets[0] : targets[targets.length - 1])
            return
        }
        // Auto page-turn when stepping off the launcher grid edges
        if (pagesView && pagesView.visible && pagesView.count > 1 && !targets[idx].inDock) {
            var contentCount = 0
            for (var c = 0; c < targets.length; ++c) {
                if (!targets[c].inDock) contentCount++
            }
            if (delta > 0 && idx === contentCount - 1 && pagesView.currentIndex < pagesView.count - 1) {
                pagesView.goToPage(pagesView.currentIndex + 1)
                pendingSelectFirst = true
                refreshTimer.restart()
                return
            }
            if (delta < 0 && idx === 0 && pagesView.currentIndex > 0) {
                pagesView.goToPage(pagesView.currentIndex - 1)
                pendingSelectLastContent = true
                refreshTimer.restart()
                return
            }
        }
        var next = (idx + delta + targets.length) % targets.length
        selectEntry(targets[next])
    }

    function moveDirection(dx, dy) {
        var targets = collectTargets()
        if (!targets.length) return
        var idx = indexOfCurrent(targets)
        if (idx < 0) {
            selectEntry(targets[0])
            return
        }
        var cur = targets[idx]
        var best = null
        var bestScore = 1e12
        for (var i = 0; i < targets.length; ++i) {
            if (i === idx) continue
            var cand = targets[i]
            var vx = cand.cx - cur.cx
            var vy = cand.cy - cur.cy
            var primary = dx !== 0 ? vx * dx : vy * dy
            var secondary = dx !== 0 ? Math.abs(vy) : Math.abs(vx)
            if (primary <= 12) continue
            // Strongly prefer items aligned along the movement axis
            var score = primary + secondary * 2.4
            if (score < bestScore) {
                bestScore = score
                best = cand
            }
        }
        if (best) {
            selectEntry(best)
            return
        }
        // Horizontal edge page-turn on launcher grid
        if (pagesView && pagesView.visible && pagesView.count > 1 && dx !== 0 && !cur.inDock) {
            if (dx > 0 && pagesView.currentIndex < pagesView.count - 1) {
                pagesView.goToPage(pagesView.currentIndex + 1)
                pendingSelectFirst = true
                refreshTimer.restart()
                return
            }
            if (dx < 0 && pagesView.currentIndex > 0) {
                pagesView.goToPage(pagesView.currentIndex - 1)
                pendingSelectLastContent = true
                refreshTimer.restart()
                return
            }
        }
        // Fallback to linear step if no 2D neighbor exists
        stepLinear(dx > 0 || dy > 0 ? 1 : -1)
    }

    function activateCurrent() {
        var targets = collectTargets()
        var idx = indexOfCurrent(targets)
        if (idx < 0) {
            if (targets.length > 0) selectEntry(targets[0])
            return
        }
        var entry = targets[idx]
        var target = entry.ma
        pressPulse.restart()
        if (entry.isInput) {
            target.forceActiveFocus()
            Qt.inputMethod.show()
        } else {
            target.clicked({
                x: entry.w / 2,
                y: entry.h / 2,
                button: Qt.LeftButton,
                buttons: Qt.LeftButton,
                modifiers: Qt.NoModifier,
                accepted: true
            })
        }
        refreshTimer.restart()
    }

    function handleKey(event) {
        if (!event) return false
        var k = event.key
        if (currentTarget && isTextInput(currentTarget) && currentTarget.activeFocus) {
            if (k === Qt.Key_Back || k === Qt.Key_Escape) {
                currentTarget.focus = false
                Qt.inputMethod.hide()
                if (keyHost) keyHost.forceActiveFocus()
                event.accepted = true
                return true
            }
            if (k === Qt.Key_HomePage || k === Qt.Key_Home) {
                currentTarget.focus = false
                Qt.inputMethod.hide()
                if (keyHost) keyHost.forceActiveFocus()
                focusActive = true
                homeRequested()
                refreshTimer.restart()
                event.accepted = true
                return true
            }
            return false
        }
        if (k === Qt.Key_HomePage || k === Qt.Key_Home) {
            focusActive = true
            homeRequested()
            refreshTimer.restart()
            event.accepted = true
            return true
        }
        if (k === Qt.Key_Back || k === Qt.Key_Escape || k === Qt.Key_Backspace) {
            focusActive = true
            backRequested()
            refreshTimer.restart()
            event.accepted = true
            return true
        }
        if (k === Qt.Key_Down || k === Qt.Key_Tab) {
            focusActive = true
            stepLinear(1)
            event.accepted = true
            return true
        }
        if (k === Qt.Key_Up || k === Qt.Key_Backtab) {
            focusActive = true
            stepLinear(-1)
            event.accepted = true
            return true
        }
        if (k === Qt.Key_Left) {
            focusActive = true
            moveDirection(-1, 0)
            event.accepted = true
            return true
        }
        if (k === Qt.Key_Right) {
            focusActive = true
            moveDirection(1, 0)
            event.accepted = true
            return true
        }
        if (k === Qt.Key_Return || k === Qt.Key_Enter || k === Qt.Key_Space) {
            focusActive = true
            activateCurrent()
            event.accepted = true
            return true
        }
        return false
    }

    function scheduleRefresh() {
        if (focusActive) refreshTimer.restart()
    }

    property bool pendingSelectFirst: false
    property bool pendingSelectLastContent: false

    Timer {
        id: refreshTimer
        interval: 120
        repeat: false
        onTriggered: {
            if (!nav.focusActive) return
            var targets = nav.collectTargets()
            if (!targets.length) {
                nav.currentTarget = null
                nav.ringVisible = false
                return
            }
            if (nav.pendingSelectFirst) {
                nav.pendingSelectFirst = false
                nav.selectEntry(targets[0])
                return
            }
            if (nav.pendingSelectLastContent) {
                nav.pendingSelectLastContent = false
                var last = targets[0]
                for (var i = 0; i < targets.length; ++i) {
                    if (!targets[i].inDock) last = targets[i]
                }
                nav.selectEntry(last)
                return
            }
            if (nav.indexOfCurrent(targets) < 0) {
                nav.selectEntry(targets[0])
            } else {
                nav.syncRing()
            }
        }
    }

    Timer {
        interval: 220
        running: nav.focusActive
        repeat: true
        onTriggered: nav.syncRing()
    }

    Rectangle {
        id: focusRing
        objectName: "carFocusRing"
        visible: nav.ringVisible
        x: nav.ringX
        y: nav.ringY
        width: nav.ringW
        height: nav.ringH
        radius: nav.ringRadius
        color: nav.palette
            ? Qt.rgba(nav.palette.highlightColor.r, nav.palette.highlightColor.g, nav.palette.highlightColor.b, 0.14)
            : Qt.rgba(0.25, 0.65, 1.0, 0.14)
        border.width: 4
        border.color: nav.palette ? nav.palette.highlightColor : "#3daee9"

        Behavior on x { NumberAnimation { duration: 110; easing.type: Easing.OutCubic } }
        Behavior on y { NumberAnimation { duration: 110; easing.type: Easing.OutCubic } }
        Behavior on width { NumberAnimation { duration: 110; easing.type: Easing.OutCubic } }
        Behavior on height { NumberAnimation { duration: 110; easing.type: Easing.OutCubic } }

        SequentialAnimation {
            id: pressPulse
            NumberAnimation { target: focusRing; property: "scale"; to: 0.94; duration: 60 }
            NumberAnimation { target: focusRing; property: "scale"; to: 1.0; duration: 90 }
        }
    }
}
