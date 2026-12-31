import sys
import unittest
from unittest.mock import Mock, patch


# Only the editor supplies these modules. Exercise the command handlers offline.
sublime = Mock()
with patch.dict(sys.modules, {
    'sublime': sublime,
    'sublime_plugin': Mock(TextCommand=object, EventListener=object),
}):
    import ArangoExec as plugin


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        sublime.reset_mock()
        sublime.find_resources.return_value = []
        plugin.selectedIndexOptions = -1
        plugin.command = plugin.Command()

    @patch.object(plugin.threading, 'Thread')
    def test_no_connections(self, thread):
        for settings in ({'connections': {}}, {'connections': None}, {}):
            sublime.load_settings.return_value = settings
            for handler in (plugin.ArangoExecCommand, plugin.ArangoExplainCommand,
                            plugin.arangoListConnection):
                with self.subTest(settings=settings, handler=handler):
                    sublime.status_message.reset_mock()
                    command = handler()
                    command.view = Mock()
                    command.view.sel.return_value = [Mock()]
                    command.view.substr.return_value = 'RETURN 1'
                    command.run(None)
                    sublime.status_message.assert_called_once()
                    self.assertIn('ArangoExec', sublime.status_message.call_args[0][0])
                    command.view.window.return_value.create_output_panel.assert_not_called()
        sublime.active_window.return_value.show_quick_panel.assert_not_called()
        thread.assert_not_called()

    @patch.object(plugin.threading, 'Thread')
    def test_connections_removed_while_choosing(self, thread):
        sublime.load_settings.return_value = {'connections': {}}
        plugin.arangoChangeConnection(0)
        plugin.command.fillDatabaseCollections()
        thread.assert_not_called()

    def test_default_and_selected_connection(self):
        options = dict(host='localhost', port=8529, database='test',
                       username='', password='')
        sublime.load_settings.return_value = {'connections': {'B': options, 'A': options}}
        self.assertEqual(plugin.command._currentOptions().name, 'A')
        plugin.selectedIndexOptions = 1
        self.assertEqual(plugin.command._currentOptions().name, 'B')
        sublime.load_settings.return_value = {'connections': {'A': options}}
        self.assertIsNone(plugin.command._currentOptions())
