import QtQuick
import Quickshell.Io

// Puts the launcher, shortcut target and service unit written by earlier releases under the
// runtime receipt check (setup_backend.py migrate(): system Python, standard library only,
// starts nothing). Service.qml runs it once when the shell loads the plugin, before the bar
// widget exists; the widget offers no action until the first run has ended (`done`) and polls
// the reader only after a successful one (`ok`). A failed run (for example while setup holds
// its lock) is retried every 30 seconds; the popup's bridge runs migrate() itself before every
// request and refuses while it fails.
Item {
  id: root
  property bool done: false
  property bool ok: false
  property string error: ""
  function start() { if (!proc.running) proc.running = true }

  Process {
    id: proc
    command: ["/usr/bin/python3", "-I", "-B", decodeURIComponent(Qt.resolvedUrl("setup_backend.py").toString().replace(/^file:\/\//, "")), "--migrate"]
    stderr: StdioCollector { onStreamFinished: root.error = String(text || "").trim().slice(-300) }
    onExited: function(code) {
      root.ok = code === 0
      if (root.ok) root.error = ""
      root.done = true
      if (!root.ok) retry.restart()
    }
  }
  Timer { id: retry; interval: 30000; onTriggered: root.start() }
}
