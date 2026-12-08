"""Диалог «Окна с преподавателем» в Telegram, без изменений схемы БД."""
from html import escape
from secrets import token_hex
from time import monotonic

from app.parser import schedule, teacher_windows as windows

BACK = {'text': '↩ К расписанию', 'callback_data': 'tw|back'}
MODES = [
    {'text': 'Отработка на паре', 'callback_data': 'tw|makeup'},
    {'text': 'Общее свободное время', 'callback_data': 'tw|free'},
]
PAGE_SIZE = 8
TTL = 600


def _keyboard(*rows):
    return {'inline_keyboard': [*rows, [BACK]]}


def _state(bot, chat_id):
    context = bot._teacher_windows.get(chat_id)
    if context and monotonic() - context['created'] > TTL:
        bot._teacher_windows.pop(chat_id, None)
        return None
    return context


def _edit(bot, chat_id, message_id, text, keyboard):
    if message_id:
        bot.edit_message(chat_id, message_id, text, keyboard)
    else:
        bot.send_message(chat_id, text, reply_markup=keyboard)


def _options(bot, chat_id, message_id, ctx, page):
    values = ctx['options']
    start = max(0, min(page, (len(values)-1)//PAGE_SIZE))*PAGE_SIZE
    teacher_stage = ctx['step'] == 'teacher'
    heading = ('Выбери преподавателя:' if teacher_stage else
               f"<b>{escape(ctx['name'])}</b>\nВыбери предмет для отработки:")
    token = ctx['token']
    rows = [[{'text': label[:90], 'callback_data': f'tw|{token}|pick|{i}'}]
            for i, (_, label) in enumerate(values[start:start+PAGE_SIZE], start)]
    nav = []
    if start:
        nav.append({'text': '◀ Назад', 'callback_data': f'tw|{token}|page|{start//PAGE_SIZE-1}'})
    if start + PAGE_SIZE < len(values):
        nav.append({'text': 'Дальше ▶', 'callback_data': f'tw|{token}|page|{start//PAGE_SIZE+1}'})
    if nav:
        rows.append(nav)
    _edit(bot, chat_id, message_id, heading, _keyboard(*rows))


def _fmt(value):
    return f'{value//60:02}:{value%60:02}'


def _render(bot, user, chat_id, message_id, ctx, subject=None):
    today = windows.campus_now()
    student = schedule.get_group_schedule(user.current_group)
    teacher = windows.teacher_schedule(ctx['teacher_id'], today.date())
    heading = 'Отработка на паре' if subject else 'Общее свободное время'
    lines = [f"<b>{heading}</b>\n{escape(ctx['name'])} · {escape(user.current_group)}"]
    if not student or not teacher:
        lines.append('\nНе получилось сверить оба расписания. Попробуй чуть позже.')
    elif subject:
        result = windows.makeups(student, teacher, user.current_group, subject, today)
        lines.append(f'\n<b>{escape(subject)}</b>')
        for d, a, b, row in result[:8]:
            room = row.get('classroom') or 'аудитория не указана'
            lines.append(f"\n{d:%d.%m} · {_fmt(a)}–{_fmt(b)}\n{escape(row['group'][:125])} · {escape(room[:140])}")
        if not result:
            lines.append('Подходящих занятий на ближайшие 14 дней по доступному расписанию нет.')
        else:
            lines.append('\nУчтён примерный запас на дорогу. Уточни у преподавателя, можно ли прийти к другой группе.')
    else:
        result = windows.shared_windows(student, teacher, today)
        for d, a, b in result[:8]:
            lines.append(f'{d:%d.%m} · {_fmt(a)}–{_fmt(b)}')
        if not result:
            lines.append('\nНе нашлось общих окон от 20 минут между занятиями на ближайшие 14 дней.')
        else:
            lines.append('\nЭто окна между занятиями, не расписание приёма. Договорись с преподавателем заранее.')
    lines.append('\nВремя Екатеринбурга. По расписанию занятий, без экзаменов и личных встреч.')
    _edit(bot, chat_id, message_id, '\n'.join(lines), _keyboard(*[[m] for m in MODES]))


def handle_callback(bot, user, chat_id, message_id, cb_id, data):
    if not data.startswith('tw|'):
        return False
    parts = data.split('|')
    action = parts[1] if len(parts) > 1 else ''
    if action == 'menu':
        bot.answer_callback(cb_id)
        _edit(bot, chat_id, message_id, 'Что ищем?', _keyboard(*[[m] for m in MODES]))
        return True
    if action == 'back':
        bot.answer_callback(cb_id)
        bot._teacher_windows.pop(chat_id, None)
        bot._cmd_schedule(user, chat_id, message_id=message_id)
        return True
    if action in ('makeup', 'free'):
        bot.answer_callback(cb_id)
        for k in list(bot._teacher_windows):
            _state(bot, k)
        prompt_id = bot.send_message_id(
            chat_id, 'Напиши фамилию преподавателя ответом на это сообщение.',
            {'force_reply': True, 'input_field_placeholder': 'Фамилия преподавателя'})
        if prompt_id:
            bot._teacher_windows[chat_id] = dict(created=monotonic(), mode=action,
                                                 prompt_id=prompt_id, step='query', token=token_hex(4))
        return True
    ctx = _state(bot, chat_id)
    if (not ctx or ctx['step'] == 'query' or len(parts) != 4 or ctx['token'] != action
            or parts[2] not in ('page', 'pick') or not parts[3].isascii() or not parts[3].isdigit()):
        bot.answer_callback(cb_id, 'Поиск закрыт. Нажми нужный режим в расписании заново.', show_alert=True)
        return True
    bot.answer_callback(cb_id)
    index = int(parts[3])
    if parts[2] == 'page':
        _options(bot, chat_id, message_id, ctx, index)
    elif index < len(ctx['options']):
        value, label = ctx['options'][index]
        try:
            if ctx['step'] == 'subject':
                _render(bot, user, chat_id, message_id, ctx, label)
                bot._teacher_windows.pop(chat_id, None)
            else:
                _select_teacher(bot, user, chat_id, message_id, ctx, value, label)
        except (ValueError, OSError):
            _error(bot, chat_id)
    return True


def _error(bot, chat_id):
    bot.send_message(chat_id, 'Не удалось прочитать расписание УрГПУ. Попробуй ещё раз позже.',
                     reply_markup=_keyboard(*[[m] for m in MODES]))


def _select_teacher(bot, user, chat_id, message_id, ctx, ident, name):
    ctx.update(teacher_id=ident, name=name)
    if ctx['mode'] == 'free':
        _render(bot, user, chat_id, message_id, ctx)
        bot._teacher_windows.pop(chat_id, None)
        return
    now = windows.campus_now()
    options = windows.subjects(windows.teacher_schedule(ident, now.date()), now)
    if not options:
        _edit(bot, chat_id, message_id, f'<b>{escape(name)}</b>\nВ ближайшем расписании нет занятий с указанием группы.',
              _keyboard(*[[m] for m in MODES]))
        bot._teacher_windows.pop(chat_id, None)
        return
    if len(options) == 1:
        _render(bot, user, chat_id, message_id, ctx, options[0])
        bot._teacher_windows.pop(chat_id, None)
        return
    ctx.update(step='subject', options=list(enumerate(options)), token=token_hex(4))
    _options(bot, chat_id, message_id, ctx, 0)


def handle_reply(bot, user, chat_id, msg, text):
    ctx = _state(bot, chat_id)
    reply = msg.get('reply_to_message') or {}
    if not ctx or ctx['step'] != 'query' or reply.get('message_id') != ctx['prompt_id'] or text.startswith('/'):
        return False
    try:
        # Never pass free-form input to the university network. Only a selected
        # directory ID is sent when fetching a teacher's public schedule.
        matches = windows.find_teachers(text) if 2 <= len(text) <= 80 and all(
            c.isalpha() or c in ' .-ёЁ' for c in text) else []
        if not matches:
            prompt_id = bot.send_message_id(chat_id, 'Не нашёл. Напиши фамилию преподавателя ещё раз.',
                                            {'force_reply': True})
            if prompt_id:
                ctx['prompt_id'] = prompt_id
        elif len(matches) == 1:
            _select_teacher(bot, user, chat_id, None, ctx, *matches[0])
        else:
            ctx.update(step='teacher', options=matches)
            _options(bot, chat_id, None, ctx, 0)
    except (ValueError, OSError):
        _error(bot, chat_id)
    return True
