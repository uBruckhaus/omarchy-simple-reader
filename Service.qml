import QtQuick

// The plugin's `service` entry point. The shell creates it once per session as soon as the
// plugin is enabled, before any bar widget (and also when the widget is not drawn, for example
// on a hidden bar), and again after a plugin update or reload. The first thing it does is the
// migration of earlier releases' launchers and service unit; the bar widget waits for it.
Item {
  id: root
  readonly property bool migrationDone: migration.done
  readonly property bool migrationOk: migration.ok
  readonly property string migrationError: migration.error

  Migration { id: migration }
  Component.onCompleted: migration.start()
}
