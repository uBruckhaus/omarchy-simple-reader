import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons as Theme
import qs.Ui as Ui
import "corners.js" as Corners

Ui.BarWidget {
  id: root
  moduleName: "ubruckhaus.simple-reader"
  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight
  readonly property bool opened: panel.opened
  readonly property bool popoutSwitchClosing: panel.popoutSwitchClosing
  function open() { if (root.migrationDone) panel.open() }
  function close() { panel.close() }
  function closeForPopoutSwitch() { panel.closeForPopoutSwitch() }

  // Corners of the popup's cards and controls, and the F12 screenshot key (the popup's Panel
  // group). Both live in this widget's shell.json entry, the defaults as no key; the reading
  // settings stay with the reader service.
  readonly property string cornersSetting: Corners.choice(String(root.setting("corners", "windows")))
  readonly property var corners: Corners.sizes(cornersSetting, Theme.Style.cornerRadius)
  readonly property bool screenshotKey: root.setting("screenshotKey", true) !== false
  function saveSetting(key, value, fallback) {
    if (!root.bar || !root.bar.shell || typeof root.bar.shell.updateEntryInline !== "function") return
    var next = Object.assign({}, root.settings || {})
    if (value === fallback) delete next[key]
    else next[key] = value
    root.bar.shell.updateEntryInline(root.moduleName, next)
  }
  function setCorners(code) { saveSetting("corners", Corners.choice(code), "windows") }
  function setScreenshotKey(on) { saveSetting("screenshotKey", on === true, true) }

  // Reading (or paused): the icon turns the theme's green.
  property bool reading: false
  property string status: "Off"
  // Status and voice/endpoint text come from files and servers: never markup in the tooltip.
  function plain(text, limit) { return String(text || "").replace(/[<>&\u0000-\u001f\u007f]+/g, " ").trim().slice(0, limit || 300) }
  property color green: "#66c98b"
  // A reader from before the watch command answers one request per connection;
  // ask it with "status" every 10 s, and retry "watch" about once a minute in
  // case setup has updated the reader since.
  property bool legacy: false
  property int legacyPolls: 0
  property int ticks: 0
  function accept(state) {
    if (state.error) { legacy = true; return }
    if (state.enabled !== undefined) reading = state.enabled === true
    if (state.status) status = state.status
    if (typeof state.sends === "string") sends = state.sends
  }
  // The servers ▶ Start sends text to, with the forwarding warning (the popup's live text while
  // open or before the service has answered watch, else the running reader's), shown in the tool
  // tip before a right-click can start reading.
  property bool watched: false
  property string sends: ""
  readonly property string sendNotice: panel.loaded && (panel.opened || !root.watched) ? panel.sendNotice : root.sends
  Connections {
    target: panel
    function onStateChanged() {
      root.accept(panel.state)
      if (typeof panel.state.sends !== "string" && panel.state.settings) root.sends = panel.sendNotice
      if (root.migrationOk && !service.connected && !probe.running) probe.running = true
    }
  }

  // Ask the reader service over its private socket. Connect only when the socket exists:
  // no socket means the service is not running, and failed connects would fill the shell log.
  Socket {
    id: service
    path: (Quickshell.env("XDG_RUNTIME_DIR") || "/run/user/" + Quickshell.env("UID")) + "/kindle-reader/control.sock"
    function ask() { write(root.legacy ? '{"command":"status"}\n' : '{"command":"watch","keep":true}\n'); flush() }
    onConnectionStateChanged: {
      if (connected) ask()
      else { root.reading = false; root.watched = false; root.status = "Off"; if (!panel.loaded) root.sends = "" }
    }
    // The connection stays open while the service runs; it only ends when the service stops.
    // Quickshell sets connected back to false by itself; setting it here, inside the error
    // signal of a closed connection, makes quickshell 0.3.2 free the socket twice and crash.
    onError: {
      if (!root.legacy) { root.reading = false; root.watched = false; root.status = "Off"; if (!panel.loaded) root.sends = "" }
      else if (++root.legacyPolls % 6 === 0) root.legacy = false
    }
    parser: SplitParser {
      onRead: function(line) {
        try {
          var data = JSON.parse(line)
          root.accept(data)
          if (typeof data.sends === "string") root.watched = true
        } catch (e) {}
      }
    }
  }
  Process {
    id: probe
    command: ["test", "-S", service.path]
    onExited: function(code) {
      if (code !== 0) { root.reading = false; root.watched = false; root.status = "Off"; if (!panel.loaded) root.sends = "" }
      else if (!service.connected) service.connected = true
    }
  }
  Timer {
    interval: 2000; repeat: true; running: root.migrationOk; triggeredOnStart: true
    onTriggered: {
      root.ticks++
      if (service.connected) service.ask()
      else if (!probe.running && (!root.legacy || root.ticks % 5 === 0)) probe.running = true
    }
  }
  FileView {
    path: (Quickshell.env("XDG_STATE_HOME") || Quickshell.env("HOME") + "/.local/state") + "/omarchy/current/theme/colors.toml"
    watchChanges: true
    onFileChanged: reload()
    onLoaded: {
      var match = text().match(/^\s*green\s*=\s*"(#[0-9a-fA-F]{6})"/m)
      if (match) root.green = match[1]
    }
  }

  // The launcher, shortcut target and service unit of earlier releases get the runtime receipt
  // check first (Migration.qml). The plugin's service (Service.qml) runs it when the shell loads
  // the plugin, before this widget exists; until that run has ended the widget offers no action
  // (clicks do nothing, the popup sends nothing) and it polls the reader only after a
  // successful run. Under a bar that gives widgets no service, the widget runs it itself.
  property var narratorService: null
  function findService() {
    var shell = root.bar ? root.bar.shell : null
    var found = shell && typeof shell.serviceFor === "function" ? shell.serviceFor(root.moduleName) : null
    if (found && found.migrationDone !== undefined) root.narratorService = found
    return root.narratorService
  }
  onBarChanged: findService()
  Component.onCompleted: findService()
  Timer { interval: 1500; running: true; onTriggered: if (!root.findService()) ownMigration.start() }
  Migration { id: ownMigration }
  readonly property bool migrationDone: narratorService ? narratorService.migrationDone === true : ownMigration.done
  readonly property bool migrationOk: narratorService ? narratorService.migrationOk === true : ownMigration.ok
  readonly property string migrationError: narratorService ? String(narratorService.migrationError || "") : ownMigration.error
  readonly property string migrationLine: !migrationDone ? "Preparing: putting the reader's launchers under the runtime check…"
    : !migrationOk ? "Launchers not yet under the runtime check (retrying): " + plain(migrationError || "unknown error") : ""

  // Right-click starts/stops directly only once the reader service is running and has reported
  // where text goes over watch; while stopped (or on an un-upgraded backend without watch sends),
  // right-click opens the popup first so configured speech/translation servers and their warning
  // are shown before reading.
  readonly property bool canQuickToggle: root.migrationDone && service.connected && root.watched
  SimpleReaderPanel { id: panel; bar: root.bar; anchorItem: button; hostWidget: root }
  Ui.BarIconButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: ""
    active: root.reading
    activeColor: root.green
    tooltipText: "Screen Narrator · "
      + (root.migrationLine !== "" ? root.migrationLine : root.plain(root.status))
      + (panel.loaded ? "\n" + panel.providerSummary.split("\n").map(function(line) { return root.plain(line) }).join("\n") : "")
      + (root.sendNotice !== "" ? "\n" + root.sendNotice.split("\n").map(function(line) { return root.plain(line, 400) }).join("\n") : "")
      + (root.migrationDone ? (root.canQuickToggle ? "\nClick: reading controls · Right-click: " + (root.reading ? "stop" : "start") + " reading" : "\nClick or right-click: open reading controls") : "")
    onPressed: function(button) {
      if (!root.migrationDone) return
      if (button === Qt.RightButton) {
        if (root.canQuickToggle) panel.request({command: "toggle"})
        else panel.open()
      } else panel.toggle()
    }
  }
}
