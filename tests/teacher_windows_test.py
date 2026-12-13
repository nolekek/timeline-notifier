"""Офлайн-проверки окон и полного пути через обработчики Telegram."""
from datetime import datetime
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.bot.telegram_bot import TelegramBot
from app.parser import schedule, teacher_windows as windows

NOW = datetime(2026, 12, 8, 8, 0, tzinfo=windows.CAMPUS_TZ)
DAY = NOW.date()
GROUP = 'МКТ-2531'
PE = 'Физическая культура'


def lesson(time, subject=PE, group='Б-252', room='101 УК М11'):
    return {'time': time, 'subject': f'{subject} (Пр.)', 'group': group, 'classroom': room}


def day(*lessons):
    return [{'date': DAY, 'lessons': list(lessons)}]


STUDENT = day(lesson('08:30–10:00'), lesson('14:15–15:45'))
TEACHER = day(
    lesson('09:00–09:45'), lesson('10:15–11:45', room='222 УК К2'),
    lesson('12:00–13:30'), lesson('12:00–13:30', group=GROUP),
    lesson('12:00–13:30', subject='История'), lesson('14:15–15:45'),
)


class TeacherWindowsTests(unittest.TestCase):
    def test_parser_keeps_group_only_when_requested(self):
        html = ('<div class="rasp-item"><span class="rasp-day">08 декабря</span>'
                '<div class="rasp-para"><span class="para-time">12:00 - 13:30</span>'
                '<div class="rasp-desc"><p>Физическая культура (Пр.)<br>'
                '<span>Зал 101 УК М11<br>Преподаватель: Иванов И.И.<br>Группа: Б-252'
                '</span></p></div></div></div>')
        self.assertNotIn('group', schedule.parse_schedule_html(html, DAY)[0]['lessons'][0])
        row = schedule.parse_schedule_html(html, DAY, include_group=True)[0]['lessons'][0]
        self.assertEqual(row['group'], 'Б-252')
        self.assertEqual(row['classroom'], 'Зал 101 УК М11')

    def test_names_and_homonyms(self):
        with patch.object(windows, '_teacher_directory', return_value={
            '1': 'Семёнов Пётр', '2': 'Семенов Иван', '3': 'Семенова Анна'}):
            self.assertEqual([x[0] for x in windows.find_teachers(' Семёнов ')], ['2', '1', '3'])

    def test_makeup_blocks_classes_travel_and_own_group(self):
        result = windows.makeups(STUDENT, TEACHER, GROUP, NOW)
        self.assertEqual([(a, b, row['group'], row['subject']) for _, a, b, row in result],
                         [(720, 810, 'Б-252', PE + ' (Пр.)'),
                          (720, 810, 'Б-252', 'История (Пр.)')])
        self.assertTrue(windows._own_group('Г-25; МКТ–2531', GROUP))

    def test_makeup_does_not_infer_missing_days(self):
        self.assertEqual(windows.makeups([], TEACHER, GROUP, NOW), [])
        self.assertEqual(windows.makeups(STUDENT, TEACHER, GROUP, NOW.replace(hour=13)), [])
        self.assertEqual(windows.makeups(day(lesson('по договорённости')), TEACHER, GROUP, NOW), [])
        self.assertEqual(windows.makeups(day(), TEACHER, GROUP, NOW), [])

    def test_makeup_outside_day_bounds_still_requires_travel_time(self):
        own = day(lesson('12:00–13:30', room='101 УК М2'))
        teacher = day(
            lesson('10:15–11:45', group='Рано, но мало времени'),
            lesson('08:30–10:00', group='До первой'),
            lesson('12:30–14:00', group='Пересечение'),
            lesson('13:50–14:05', group='Поздно, но мало времени'),
            lesson('14:15–15:45', group='После последней'),
            lesson('16:00–17:30', group=GROUP),
        )
        result = windows.makeups(own, teacher, GROUP, NOW)
        self.assertEqual([(a, b, row['group']) for _, a, b, row in result],
                         [(510, 600, 'До первой'), (855, 945, 'После последней')])
        self.assertEqual(windows.shared_windows(own, teacher, NOW), [])

    def test_shared_windows_merge_nested_and_skip_short_or_past(self):
        t = day(lesson('09:30–11:00'), lesson('10:00–10:30'), lesson('13:40–14:00'),
                lesson('15:00–16:00'))
        self.assertEqual(windows.shared_windows(STUDENT, t, NOW), [(DAY, 660, 820)])
        self.assertEqual(windows.shared_windows(STUDENT, t, NOW.replace(hour=13, minute=30)),
                         [])
        self.assertEqual(windows.shared_windows(STUDENT, [], NOW), [])

    def test_teacher_search_restores_persistent_menu(self):
        class User:
            current_group = GROUP
            state = 'ready'
            is_registered = True
            planner_input = None

        for theme_new, theme_femboy in ((False, False), (False, True), (True, False)):
            for outcome in ('single', 'multiple', 'missing', 'error', 'schedule', 'cancel'):
                with self.subTest(theme_new=theme_new, theme_femboy=theme_femboy, outcome=outcome):
                    user = User()
                    user.theme_new = theme_new
                    user.new_unlocked = theme_new
                    user.theme_femboy = theme_femboy
                    bot = TelegramBot(None)
                    chat = {'id': 42, 'type': 'private'}
                    matches = {'single': [('1', 'Веденина О. А.')], 'multiple': [
                        ('1', 'Веденина О. А.'), ('2', 'Веденина П. А.')]}.get(outcome, [])
                    sent = []
                    def capture(chat_id, text, reply_markup=None):
                        sent.append((text, reply_markup))
                        return 10

                    with (patch.object(bot, '_get_or_create_user', return_value=user),
                          patch.object(bot, 'is_maintenance_mode', return_value=False),
                          patch.object(bot, 'send_message', side_effect=capture),
                          patch.object(bot, 'send_message_id', side_effect=capture),
                          patch.object(bot, 'answer_callback'),
                          patch('app.models.db.session.commit'),
                          patch.object(windows, 'campus_now', return_value=NOW),
                          patch.object(windows, 'find_teachers', return_value=matches,
                                       side_effect=OSError('offline') if outcome == 'error' else None) as find,
                          patch.object(windows, 'teacher_schedule', return_value=TEACHER),
                          patch.object(schedule, 'get_group_schedule', return_value=STUDENT),
                          patch.object(schedule, 'get_schedule_view', return_value='Расписание')):
                        bot._handle_callback({'id': 'cb', 'message': {'chat': chat, 'message_id': 9},
                                              'data': 'tw|makeup'})
                        self.assertEqual(sent[-1][1], bot._main_keyboard(user))
                        self.assertIn('обычным сообщением', sent[-1][0])
                        find.assert_not_called()
                        sent.clear()
                        bot._handle_message({'chat': chat,
                            'text': {'schedule': '/schedule', 'cancel': '/cancel'}.get(outcome, 'Веденина')})
                        self.assertTrue(sent)
                        self.assertEqual(sent[0][1], bot._main_keyboard(user))
                        self.assertTrue(sent[0][1]['is_persistent'])
                        self.assertFalse(any((markup or {}).get('force_reply') for _, markup in sent))
                        if outcome == 'schedule':
                            find.assert_not_called()
                            self.assertIn('tw|menu', repr(sent[-1][1]))
                        if outcome == 'missing':
                            self.assertIn('tw|makeup', repr(sent[-1][1]))
                        if outcome == 'multiple':
                            self.assertIn('|pick|', repr(sent[-1][1]))
                        else:
                            self.assertNotIn('42', bot._teacher_windows)

    def test_bot_paths_and_cross_chat_rejection(self):
        class User:
            current_group = GROUP
            state = 'ready'
            is_registered = False
        bot = TelegramBot(None)
        sent = []

        def capture(chat, text, reply_markup=None):
            sent.append((chat, text, reply_markup))
            return len(sent) + 99

        def callback(data, chat=42):
            bot._handle_callback({'id': 'cb', 'message': {'chat': {'id': chat, 'type': 'private'},
                                                         'message_id': 9}, 'data': data})

        def reply(chat=42, text='Иванов', ref=102):
            bot._handle_message({'chat': {'id': chat, 'type': 'private'},
                                 'text': text, 'reply_to_message': {'message_id': ref}})

        with (patch.object(bot, '_get_or_create_user', return_value=User()),
              patch.object(bot, 'is_maintenance_mode', return_value=False),
              patch.object(bot, 'send_message', side_effect=capture),
              patch.object(bot, 'send_message_id', side_effect=capture),
              patch.object(bot, 'edit_message', side_effect=lambda c, m, t, k: capture(c,t,k)),
              patch.object(bot, 'answer_callback') as ack,
              patch.object(windows, 'campus_now', return_value=NOW),
              patch.object(windows, 'find_teachers', return_value=[('1','Иванов А.'), ('2','Иванов Б.')]),
              patch.object(windows, 'teacher_schedule', return_value=TEACHER),
              patch.object(schedule, 'get_group_schedule', return_value=STUDENT),
              patch.object(schedule, 'get_schedule_view', return_value='Расписание')):
            bot._handle_message({'chat': {'id': 42, 'type': 'private'}, 'text': '/schedule'})
            self.assertIn('tw|menu', repr(sent[-1][2]))
            callback('tw|menu')
            self.assertIn('tw|makeup', repr(sent[-1][2]))
            self.assertIn('tw|free', repr(sent[-1][2]))
            callback('tw|makeup')
            self.assertIsNone(sent[-1][2])
            self.assertIn('обычным сообщением', sent[-1][1])
            bot._handle_message({'chat': {'id': 42, 'type': 'private'}, 'text': 'Иванов'})
            teacher_btn = sent[-1][2]['inline_keyboard'][0][0]['callback_data']
            callback(teacher_btn, chat=99)
            self.assertTrue(ack.call_args.kwargs['show_alert'])
            callback(teacher_btn)
            self.assertIn('12:00–13:30', sent[-1][1])
            self.assertIn('Б-252', sent[-1][1])
            self.assertIn(PE, sent[-1][1])
            self.assertIn('История', sent[-1][1])
            self.assertNotIn('Выбери предмет', sent[-1][1])
            callback(teacher_btn)
            self.assertTrue(ack.call_args.kwargs['show_alert'])
            callback('tw|free')
            ref = bot._teacher_windows['42']['prompt_id']
            reply(ref=ref)
            callback(sent[-1][2]['inline_keyboard'][0][0]['callback_data'])
            self.assertIn('Общее свободное время', sent[-1][1])
            self.assertIn('это окна', sent[-1][1].lower())


if __name__ == '__main__':
    unittest.main()
