"""Exercise actual UI mutation methods without requiring a graphical Kivy runtime."""
import copy
import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from task_storage import StorageError, TaskStore


def load_app_class():
    stubs = {}
    classes = {'kivy.app': 'App', 'kivy.uix.boxlayout': 'BoxLayout',
               'kivy.uix.textinput': 'TextInput', 'kivy.uix.button': 'Button',
               'kivy.uix.label': 'Label', 'kivy.uix.scrollview': 'ScrollView',
               'kivy.uix.gridlayout': 'GridLayout', 'kivy.uix.popup': 'Popup',
               'kivy.uix.spinner': 'Spinner'}
    for module_name, class_name in classes.items():
        module = types.ModuleType(module_name)
        setattr(module, class_name, type(class_name, (), {}))
        stubs[module_name] = module
    window = types.ModuleType('kivy.core.window')
    window.Window = types.SimpleNamespace()
    metrics = types.ModuleType('kivy.metrics')
    metrics.dp = lambda x: x
    stubs.update({'kivy.core.window': window, 'kivy.metrics': metrics})
    spec = importlib.util.spec_from_file_location('task_app_under_test', 'main.py')
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
    return module.TaskApp


TaskApp = load_app_class()


class Widget:
    """Minimal widget tree for exercising the bindings created by TaskApp.build."""
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)
        self.children = []

    def add_widget(self, child):
        self.children.append(child)

    def clear_widgets(self):
        self.children.clear()

    def setter(self, key):
        return lambda _, value: setattr(self, key, value)

    def bind(self, **callbacks):
        self.__dict__.update(callbacks)

    def find(self, text):
        if getattr(self, 'text', None) == text:
            return self
        for child in self.children:
            found = child.find(text)
            if found:
                return found

    def press(self, text):
        button = self.find(text)
        button.on_press(button)


class AppPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = TaskApp()
        self.app.store = TaskStore(Path(self.temp.name) / 'tasks.json')
        self.app.store.save([{'text': 'first', 'done': False, 'tags': ['tag'],
                              'subtasks': [{'text': 'sub', 'done': False}], 'unknown': 42},
                             {'text': 'second', 'done': True}])
        self.app.tasks = self.app.store.load()
        self.app._saved_tasks = copy.deepcopy(self.app.tasks)
        self.messages = []
        self.app._storage_message = self.messages.append
        self.app._render = lambda: None
        self.app.search_text = self.app.filter_category = ''
        self.app.filter_priority = self.app.filter_tag = ''
        self.app.hide_done = False

    def build_ui(self, tasks):
        self.app.store.save(tasks)
        self.app.user_data_dir = self.temp.name
        del self.app._render
        self.app._notify_due = Mock()
        self.app._message = Mock()
        self.popup = Mock()
        widgets = dict.fromkeys(('Button', 'Label', 'BoxLayout', 'GridLayout',
                                 'TextInput', 'Spinner', 'ScrollView'), Widget)
        widgets.update(Popup=self.popup, Thread=Mock())
        for change in (patch.dict(TaskApp.build.__globals__, widgets),
                       patch.dict(sys.modules, {'kivy.core.text': Mock()})):
            change.start()
            self.addCleanup(change.stop)
        return self.app.build()

    def test_success_updates_snapshot(self):
        self.app.toggle(0)
        self.assertTrue(self.app.tasks[0]['done'])
        self.assertEqual(self.app._saved_tasks, self.app.tasks)
        self.assertEqual(self.app.store.load(), self.app.tasks)

    def test_save_failure_rolls_back_every_top_level_operation(self):
        for operation in [lambda: self.app.toggle(0), lambda: self.app.delete(0),
                          lambda: self.app.move_down(0), lambda: self.app.move_up(1),
                          lambda: self.app._cycle_task_priority(0)]:
            with self.subTest(operation=operation):
                before = copy.deepcopy(self.app.tasks)
                with patch.object(self.app.store, 'save', side_effect=StorageError('disk full')):
                    operation()
                self.assertEqual(self.app.tasks, before)
                self.assertEqual(self.app.store.load(), before)
        self.assertEqual(len(self.messages), 5)

    def test_bulk_delete_confirms_only_visible_completed_and_can_cancel(self):
        match = dict(text='Find me', category='A', tags=['x'], priority='high', done=True)
        root = self.build_ui([match, dict(match, category='B'), dict(match, tags=[]),
                              dict(match, priority='low'), dict(match, text='other'),
                              dict(match, done=False), match])
        root.press('A')
        root.press('#x')
        root.press('優先度: 全て')
        self.app.search_input.text(self.app.search_input, 'FIND')
        before = self.app.store.load()
        root.press('完了を削除')
        dialog = self.popup.call_args.kwargs['content']
        self.assertIsNotNone(dialog.find('表示中の完了タスクを2件削除しますか？'))
        dialog.press('キャンセル')
        self.assertEqual(self.app.tasks, before)
        self.assertEqual(self.app.store.load(), before)
        root.press('完了を削除')
        self.popup.call_args.kwargs['content'].press('2件削除')
        self.assertEqual(self.app.tasks, before[1:-1])
        self.assertEqual(self.app.store.load(), before[1:-1])

    def test_bulk_delete_failure_restores_visible_and_hidden_rows(self):
        root = self.build_ui([dict(text='one', done=True, category='A'),
                              dict(text='two', done=True, category='B')])
        root.press('A')
        before = self.app.store.load()
        root.press('完了を削除')
        with patch.object(self.app.store, 'save', side_effect=StorageError('disk full')):
            self.popup.call_args.kwargs['content'].press('1件削除')
        self.assertEqual(self.messages, ['disk full'])
        self.assertEqual(self.app.tasks, before)
        self.assertEqual(self.app.store.load(), before)
        self.assertIsNotNone(root.find('[s]one[/s]'))

    def test_hidden_or_changed_selection_never_deletes(self):
        root = self.build_ui([dict(text='one', done=True)])
        with patch.object(self.app.store, 'save') as save:
            root.press('完了を削除')
            root.press('完了を隠す')
            self.popup.call_args.kwargs['content'].press('1件削除')
            root.press('完了を削除')
            save.assert_not_called()
        self.assertEqual(len(self.app.tasks), 1)
        self.app._message.assert_called_with('完了を削除', '表示中の完了タスクはありません。')

    def test_filtered_arrows_swap_visible_neighbors(self):
        root = self.build_ui([dict(text='a', category='A'), dict(text='b', category='B'),
                              dict(text='c', category='A')])
        root.press('A')
        root.press('↓')
        self.assertEqual([t['text'] for t in self.app.store.load()], ['c', 'b', 'a'])
        self.app.list_layout.children[1].press('↑')
        self.assertEqual([t['text'] for t in self.app.store.load()], ['a', 'b', 'c'])

    def test_parent_draft_survives_subtask_failure_and_retry(self):
        self.build_ui([dict(text='original', extra=42)])
        self.app._open_popup(0)
        editor = self.popup.call_args.kwargs['content']
        editor.find('original').text = 'draft'
        editor.press('サブタスク管理 (0件)')
        self.popup.return_value.dismiss.assert_not_called()
        child = self.popup.call_args.kwargs['content']
        field = next(w for w in child.children[-2].children
                     if getattr(w, 'hint_text', '') == '新しいサブタスク')
        field.text = 'retry'
        with patch.object(self.app.store, 'save', side_effect=StorageError('disk full')):
            child.press('追加')
        self.assertEqual(field.text, 'retry')
        self.assertEqual(self.app.store.load()[0]['subtasks'], [])
        field.text = 'saved'
        child.press('追加')
        child.press('閉じる')
        self.assertIsNotNone(editor.find('サブタスク管理 (1件)'))
        self.assertEqual(self.app.store.load()[0]['text'], 'original')
        editor.press('保存')
        saved = self.app.store.load()[0]
        self.assertEqual(saved['text'], 'draft')
        self.assertEqual(saved['subtasks'], [{'text': 'saved', 'done': False}])
        self.assertEqual(saved['extra'], 42)

    def test_repeat_requires_a_valid_due_date_and_can_be_repaired(self):
        root = self.build_ui([dict(text='daily', due='', repeat='daily')])
        root.press('↻')
        self.app._message.assert_called_once()
        self.app._open_popup(0)
        editor = self.popup.call_args.kwargs['content']
        due = next(w for w in editor.children if getattr(w, 'hint_text', '') == '期限 (YYYY-MM-DD)')
        for invalid in ('', '2026-02-30', '9999-12-31'):
            due.text = invalid
            editor.press('保存')
            self.popup.return_value.dismiss.assert_not_called()
            self.assertEqual(self.app.store.load()[0]['due'], '')
        due.text = '2028-02-28'
        editor.press('保存')
        root.press('↻')
        self.assertEqual(self.app.store.load()[0]['due'], '2028-02-29')

    def test_subtask_and_tag_edits_roll_back_as_deep_copy(self):
        before = copy.deepcopy(self.app.tasks)
        self.app.tasks[0]['subtasks'][0]['done'] = True
        self.app.tasks[0]['tags'].append('new')
        with patch.object(self.app.store, 'save', side_effect=StorageError('failure')):
            self.assertFalse(self.app._save())
        self.assertEqual(self.app.tasks, before)
        self.assertEqual(self.app._saved_tasks, before)
        self.assertEqual(self.app.tasks[0]['unknown'], 42)

    def test_blocked_store_rejects_ui_add_without_overwriting(self):
        before = self.app.store.path.read_bytes()
        self.app.store.blocked = True
        self.app.store.notice = 'read only'
        self.app.tasks.append({'text': 'new', 'done': False})
        self.assertFalse(self.app._save())
        self.assertEqual(self.app.store.path.read_bytes(), before)
        self.assertEqual(len(self.app.tasks), 2)
