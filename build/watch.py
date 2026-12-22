#!/usr/bin/env python3
"""Утренний присмотр за афишей. Работает на VPS, GitHub Actions служит резервом.

  python3 watch.py ask     — вчера был концерт? спросить в телеграме
  python3 watch.py apply   — разобрать чат один раз
  python3 watch.py listen  — слушать чат почти час длинным опросом
  python3 watch.py report  — что изменилось у чужих афиш и не умерли ли ссылки

Сборка и так не показывает прошедшее, но в tour.json оно остаётся — иначе
вопрос про одну и ту же вчерашнюю дату приходил бы вечно. Поэтому на кнопку
«Да, убрать» под вопросом дата вычёркивается из данных, а сайт пересобирается.
Заказчик просил не делать этого молча, поэтому между «увидели» и «выложили»
стоит его подтверждение — и подтверждение это только кнопка, не слово в
тексте: свободным сообщением можно написать что угодно ещё, отдельно, и оно
просто ляжет в ящик, не задев вопрос.

Токен бота и номер чата берутся из переменных окружения TG_TOKEN и TG_CHAT.
В коде и в репозитории их нет и быть не должно — они лежат в секретах GitHub.
"""
import datetime, hmac, json, os, pathlib, subprocess, sys, time
import urllib.error, urllib.parse, urllib.request
from html import escape

HERE    = pathlib.Path(__file__).parent
TOUR    = HERE / "tour.json"
PENDING = HERE / "pending.json"
INBOX   = HERE / "inbox.jsonl"
DONE    = HERE / "done.json"      # когда в последний раз спрашивали и слали сводку

MSK = datetime.timezone(datetime.timedelta(hours=3))

def msk():
    """Москва без перевода часов — UTC+3 круглый год."""
    return datetime.datetime.now(MSK)


def done_read():
    try: return json.loads(DONE.read_text(encoding="utf-8"))
    except Exception: return {}


def done_write(**kw):
    d = done_read(); d.update(kw)
    DONE.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

TOKEN = os.environ.get("TG_TOKEN", "")
CHAT  = os.environ.get("TG_CHAT", "")

# сколько ждём ответа, прежде чем спросить заново
PATIENCE = datetime.timedelta(days=2)

# Данные двух кнопок под вопросом «убрать?». Раньше ответом был текст — «да»,
# «ага», «убирай» и так далее, — и любое сообщение длиннее одного слова из
# списка не совпадало и уходило в ящик как есть, вместе с самим «да» внутри
# него. Кнопка однозначна: нажатие — это нажатие, а не потом «правильное»
# слово в потоке текста, и текст теперь всегда идёт в ящик, что бы в нём ни
# было — даже если это буквально «да».
REMOVE_YES = "remove:yes"
REMOVE_NO  = "remove:no"


class NotSetUp(Exception):
    """Бота ещё не завели. Это не поломка — просто молчим и выходим по-хорошему."""


def tg(method, **params):
    """Запрос к боту."""
    if not TOKEN or not CHAT:
        raise NotSetUp
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    data = urllib.parse.urlencode(params).encode()
    try:
        with urllib.request.urlopen(url, data=data, timeout=30) as r:
            out = json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        # Телеграм объясняет отказ в теле ответа, а urllib его проглатывает и
        # оставляет голый «403 Forbidden». Без этого текста причину не понять:
        # 403 — это и «не нажали Start у бота», и «бота заблокировали».
        try:   why = json.loads(e.read().decode()).get("description", "")
        except Exception: why = ""
        sys.exit(f"телеграм отказал ({e.code}): {why or e.reason}")
    if not out.get("ok"):
        sys.exit(f"телеграм отказал: {out.get('description')}")
    return out["result"]


def say(text, **kw):
    return tg("sendMessage", chat_id=CHAT, text=text,
              parse_mode="HTML", disable_web_page_preview="true", **kw)


def remove_keyboard():
    """Разметка двух кнопок под вопросом «убрать?»."""
    return json.dumps({"inline_keyboard": [[
        {"text": "Да, убрать",  "callback_data": REMOVE_YES},
        {"text": "Нет, оставить", "callback_data": REMOVE_NO},
    ]]})


def clear_keyboard(message_id):
    """Снимает кнопки с уже отвеченного вопроса — чтобы повторное нажатие
    на старое сообщение ничего не могло сделать. Не критично для дела:
    если Телеграм откажет (сообщение слишком старое и т.п.), просто
    останутся видны неработающие кнопки — не повод ронять весь прогон."""
    try:
        tg("editMessageReplyMarkup", chat_id=CHAT, message_id=message_id,
           reply_markup=json.dumps({"inline_keyboard": []}))
    except SystemExit:
        pass


def events():
    return json.loads(TOUR.read_text(encoding="utf-8"))["events"]


def past(today):
    """Даты, которые уже прошли, но всё ещё лежат в данных.

    Смотрим не только вчерашний день: если задача не отработала несколько
    суток подряд, накопившееся не должно потеряться."""
    return sorted([e for e in events() if e["date"] < today], key=lambda e: e["date"])


MONTHS = {1:"января",2:"февраля",3:"марта",4:"апреля",5:"мая",6:"июня",7:"июля",
          8:"августа",9:"сентября",10:"октября",11:"ноября",12:"декабря"}
WD = ["пн","вт","ср","чт","пт","сб","вс"]

def human(iso):
    """25 августа, вт — вместо 2026-08-25. Бот пишет человеку, а не машине."""
    d = datetime.date.fromisoformat(iso)
    return f"{d.day} {MONTHS[d.month]}, {WD[d.weekday()]}"


def plural(n, one, few, many):
    """Русский счёт: 1 письмо, 2 письма, 5 писем. Двадцать первое — снова одно."""
    n = abs(n) % 100
    if 11 <= n <= 14: return many
    n %= 10
    if n == 1:        return one
    if 2 <= n <= 4:   return few
    return many


# ------------------------------------------------------------------ спросить
def ask():
    """Спрашиваем раз в сутки, в шесть утра по Москве или при первой
    возможности после.

    Не «ровно в шесть»: расписание GitHub опаздывает непредсказуемо, и если
    привязаться к часу на стенных часах, опоздавший прогон промахнётся мимо
    окна и не спросит вовсе. Поэтому условие простое — наступило ли уже шесть
    утра и не спрашивали ли сегодня. Первый же прогон после шести и сработает.
    Раньше этого не было, оттого вопросы и приходили в случайное время: то в
    11 утра, то в два часа дня, когда GitHub соизволял запустить задачу или
    когда я дёргал её руками."""
    now = msk()
    if now.hour < 6:
        print(f"ещё нет шести утра по Москве ({now:%H:%M}) — молчим"); return
    if done_read().get("ask") == now.date().isoformat():
        print("сегодня уже спрашивали"); return

    today = now.date().isoformat()
    gone  = past(today)
    if not gone:
        print("прошедших дат нет — молчим"); return

    previous = json.loads(PENDING.read_text(encoding="utf-8")) if PENDING.exists() else None
    if previous:
        asked = datetime.datetime.fromisoformat(previous["asked"])
        if datetime.datetime.now(datetime.timezone.utc) - asked < PATIENCE:
            print("вопрос уже задан, ждём ответа"); return

    lines = [f'· {human(e["date"])} — {e["city"]}' + (f' · {e["venue"]}' if e.get("venue") else "")
             for e in gone]
    head = ("Этот концерт прошёл, но всё ещё висит на сайте:" if len(gone) == 1 else
            "Эти концерты прошли, но всё ещё висят на сайте:")
    msg = say("<b>Афиша</b>\n\n" + head + "\n" + "\n".join(lines) + "\n\nУбрать?",
              reply_markup=remove_keyboard())

    PENDING.write_text(json.dumps({
        "asked":  datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "dates":  [e["date"] for e in gone],
        "ids":    [e["id"] for e in gone],
        "msg_id": msg["message_id"],
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    done_write(ask=today)
    if previous and previous.get("msg_id"):
        clear_keyboard(previous["msg_id"])
    print(f"спросил про {len(gone)} дат")
    return True


# ------------------------------------------------------------------ ответить
def apply():
    """Разбор чата один раз — как его зовёт задача по расписанию."""
    print("publish=1" if once() else "publish=0")


def listen(minutes=50):
    """Держит длинный опрос: телеграм отвечает в тот же миг, как пришло сообщение.

    Ради этого всё и затевалось. Расписание GitHub на частых интервалах не
    работает: «каждые 20 минут» он на деле запускал раз в три часа, и ответ
    «да» ждал полдня. Один прогон, который слушает почти час, покрывает эту
    дыру: реакция приходит за секунды, а не за три часа."""
    end = time.monotonic() + minutes * 60
    while time.monotonic() < end:
        verdict, letters = once(wait=25, detail=True)
        if verdict:
            print("publish=1"); return
        if letters:
            # Выходим сразу, как что-то пришло: состояние сохраняется только
            # в конце прогона, и держать письмо в памяти ещё сорок минут —
            # значит рисковать им зря. Следующий часовой прогон продолжит
            # слушать, а письмо уже будет лежать в репозитории.
            print("письмо получено, выходим — состояние сохранится")
            print("publish=0"); return
    print("publish=0")


def once(wait=0, detail=False, persist=None):
    """Разбирает чат: ответ на заданный вопрос и всё остальное — в почтовый ящик.

    Печатает publish=1, если сайт надо перевыложить.

    Постоянный процесс сохраняет изменения до подтверждения offset.
    Номер обновления защищает письма от повторов при сбое после сохранения.

    На вопрос «убрать?» отвечают только кнопки под самим сообщением — любой
    текст, что бы в нём ни было написано, всегда уходит в ящик как есть.
    Кнопка проверяется по номеру сообщения, к которому приклеена: нажатие на
    вопрос, который уже не тот, что ждём (ответили раньше, спросили заново),
    ни на что не влияет."""
    p = json.loads(PENDING.read_text(encoding="utf-8")) if PENDING.exists() else None

    verdict, letters, last_id = None, [], 0
    schedule, accepted, handled = None, [], set()
    updates = tg("getUpdates", timeout=wait, allowed_updates='["message","callback_query"]')
    for u in updates:
        last_id = max(last_id, u.get("update_id", 0))

        cq = u.get("callback_query")
        if cq:
            if str(cq.get("message", {}).get("chat", {}).get("id")) != str(CHAT):
                continue
            mid = cq["message"].get("message_id")
            action = cq.get("data", "")
            ticket = action.startswith(("ticket:", "skip:ticket:"))
            if ticket:
                if schedule is None:
                    schedule = json.loads(TOUR.read_text(encoding="utf-8"))
                choice = ticket_choice(cq, schedule) if mid and mid not in handled else None
                current = bool(choice)
                if choice:
                    handled.add(mid)
                    if action.startswith("ticket:"):
                        e, url, kind = choice
                        e.update(ticketUrl=url, source=kind, status="on_sale")
                        accepted.append(e)
            else:
                current = bool(p) and mid == p.get("msg_id")
            try:
                tg("answerCallbackQuery", callback_query_id=cq["id"],
                   **({} if current else {"text": "Этот вопрос уже не актуален"}))
            except SystemExit as error:
                # Бот может получить нажатие после истечения срока ответа
                # на всплывающее уведомление. Само нажатие ещё можно обработать.
                if "query is too old" not in str(error).lower():
                    raise
                print("Telegram уже не принимает ответ на всплывающее уведомление")
            if ticket:
                continue
            if current:
                if cq.get("data") == REMOVE_YES: verdict = True
                elif cq.get("data") == REMOVE_NO: verdict = False
            else:
                print("нажата кнопка под старым вопросом")
            continue

        m = u.get("message") or {}
        if str(m.get("chat", {}).get("id")) != str(CHAT): continue
        t = (m.get("text") or "").strip()
        # Всё, что пишут текстом, — это правки от заказчика: концерт в уже
        # вышедший месяц, отмена, новая ссылка, а иногда и то же самое «да»
        # словами, а не кнопкой. Скрипт их не понимает и понимать не должен —
        # он складывает их в ящик, разбирать буду я, когда мы сядем за сайт.
        #
        if t:
            letters.append({"at": m.get("date", 0), "text": t, "update_id": u["update_id"]})

    if letters and INBOX.exists():
        saved = {json.loads(line).get("update_id") for line in INBOX.read_text(encoding="utf-8").splitlines()}
        letters = [letter for letter in letters if letter["update_id"] not in saved]

    if letters:
        with INBOX.open("a", encoding="utf-8") as f:
            for letter in letters:
                f.write(json.dumps(letter, ensure_ascii=False) + "\n")

    if accepted:
        TOUR.write_text(json.dumps(schedule, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if verdict:
        remove_past_events(p)
    if verdict is not None:
        PENDING.unlink()

    if persist and (letters or verdict is not None or accepted):
        persist()
    elif verdict or accepted:
        subprocess.run([sys.executable, str(HERE / "site.py"), "build"], check=True)
        subprocess.run([sys.executable, str(HERE / "deploy.py")], check=True)

    if last_id:
        tg("getUpdates", offset=last_id + 1, limit=1, timeout=0)

    for mid in sorted(handled):
        clear_keyboard(mid)
    for event in accepted:
        say(f'Добавил ссылку на билеты · {human(event["date"])} · {escape(event["city"])}. '
            'Сайт обновится автоматически.')
    if verdict is not None:
        clear_keyboard(p["msg_id"])
    if letters:
        n = len(letters)
        say(("Записал." if n == 1 else
             f"Записал, {n} {plural(n, 'письмо', 'письма', 'писем')}.")
            + " Разберу, когда сядем за сайт — покажу, что поменяю, "
              "и выложу после твоего слова.")
        print(f"в ящик легло {len(letters)}")

    if verdict is False:
        say("Хорошо, оставляю как есть. Спрошу снова, когда появится ещё одна прошедшая дата.")
        print("сказано «нет»")
    elif verdict:
        dates = ", ".join(human(date) for date in p["dates"])
        say(f"Убрал из расписания: {dates}. Сайт обновится автоматически. "
            "Больше ничего делать не нужно.")
    publish = bool(verdict or accepted)
    return (publish, bool(letters)) if detail else publish


def remove_past_events(question):
    # Вычёркиваем даты из самих данных. Сборка их и так не показывает, но в
    # tour.json они остаются — и тогда вопрос про них приходил бы каждое утро
    # до скончания века. История не теряется: она в истории репозитория.
    d = json.loads(TOUR.read_text(encoding="utf-8"))
    ids   = set(question.get("ids") or [])
    dates = set(question.get("dates") or [])
    keep  = (lambda e: e["id"] not in ids) if ids else (lambda e: e["date"] not in dates)
    before = len(d["events"])
    d["events"] = [e for e in d["events"] if keep(e)]
    TOUR.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"вычеркнуто из данных: {before - len(d['events'])}")

# ------------------------------------------------------------------- сводка
def ticket_key(e, url, kind, day):
    # Нельзя подставить другой URL, изменить событие или использовать старое
    # предложение после правки афиши. В callback_data помещается только подпись.
    payload = json.dumps([CHAT, day, e, url, kind], sort_keys=True).encode()
    mac = hmac.new(TOKEN.encode(), payload, "sha256").hexdigest()[:32]
    return f"ticket:{kind}:{day}:{mac}"


def ticket_proposal(e, show, today):
    import reconcile
    kind = "venue" if show.club else "operator"
    code = ticket_key(e, show.url, kind, today.isoformat())
    details = dict(e, venue=e.get("venue") or show.venue)
    when = e.get("time") or show.time
    text = ("<b>Появились билеты</b>\n" + escape(reconcile.label(details)) +
            (" · " + escape(when) if when else "") +
            "\n" + reconcile.link(show) + "\n\nДобавить эту ссылку на сайт?")
    keyboard = {"inline_keyboard": [[{"text": "Добавить ссылку", "callback_data": code},
                                     {"text": "Пропустить", "callback_data": "skip:" + code}]]}
    return text, {"reply_markup": json.dumps(keyboard)}


def ticket_choice(cq, schedule):
    code = cq.get("data", "").removeprefix("skip:")
    parts = code.split(":")
    if len(parts) != 4 or parts[1] not in ("venue", "operator") or not code.isascii():
        return None
    kind, day = parts[1:3]
    today = msk().date()
    if not (today - datetime.timedelta(days=6)).isoformat() <= day <= today.isoformat():
        return None
    for entity in cq["message"].get("entities", []):
        url = entity.get("url", "")
        if entity.get("type") != "text_link" or not url.startswith("https://"):
            continue
        for e in schedule["events"]:
            if e.get("ticketUrl") or e["status"] == "on_sale" or e["date"] < today.isoformat():
                continue
            if hmac.compare_digest(code, ticket_key(e, url, kind, day)):
                return e, url, kind
    return None


def chunks(lines):
    block = ""
    for line in lines:
        if len(block) + len(line) > 3700 and block:
            yield block
            block = ""
        block = (block + "\n" + line).strip()
    if block:
        yield block


def weekly_messages(today):
    import reconcile
    data = json.loads(TOUR.read_text(encoding="utf-8"))
    lines, proposals = reconcile.review(data, today)
    try:
        dns = subprocess.run([sys.executable, str(HERE / "dns.py"), "check"],
                             capture_output=True, text=True, timeout=90)
        if dns.returncode or "сменились" in dns.stdout:
            lines.append("\n<b>DNS</b>\n" + escape(dns.stdout.strip() or "Не удалось проверить записи"))
    except (OSError, subprocess.TimeoutExpired):
        lines.append("Не удалось проверить DNS.")
    for body in chunks(lines):
        yield body, {}
    for event, show in proposals:
        yield ticket_proposal(event, show, today)


def report(vps=False):
    """Отправляем один раз в неделю. На VPS отдельное состояние вне Git
    позволяет продолжить после сбоя, не блокируя обработку кнопок."""
    now = msk()
    if now.weekday() == 0 and now.hour < 10:
        return
    week = f"{now.isocalendar().year}-{now.isocalendar().week}"
    state = pathlib.Path.home() / ".local/state/linda-afisha/weekly.json"
    if done_read().get("report") == week:
        print("сводка на этой неделе уже была")
        return
    saved = {}
    if vps:
        state.parent.mkdir(parents=True, exist_ok=True)
        if state.exists():
            saved = json.loads(state.read_text())
        if saved.get("week") == week and saved.get("sent"):
            return
    if saved.get("week") != week:
        saved = {"week": week, "queue": list(weekly_messages(now.date()))}
    if not saved["queue"]:
        raise RuntimeError("Недельная сверка не сформировала сообщение")
    while saved["queue"]:
        text, params = saved["queue"][0]
        say(text, **params)
        saved["queue"].pop(0)
        if vps:
            saved["sent"] = not saved["queue"]
            tmp = state.with_suffix(".tmp")
            tmp.write_text(json.dumps(saved, ensure_ascii=False))
            tmp.replace(state)
    if not vps:
        done_write(report=week)
    print("сводка отправлена")


# ---------------------------------------------------------------- диагностика
def whoami():
    """Кто мы для телеграма и кто нам писал. Ничего не отправляет.

    Нужна, когда бот молчит: показывает, тот ли это бот и совпадает ли номер
    чата в секрете с тем, из которого реально приходят сообщения."""
    me = tg("getMe")
    print(f"бот: @{me.get('username')} (id {me.get('id')})")
    print(f"TG_CHAT в секрете: {CHAT}")
    chats = {}
    for u in tg("getUpdates", timeout=0, allowed_updates='["message"]'):
        c = (u.get("message") or {}).get("chat") or {}
        if c.get("id"):
            chats[c["id"]] = c.get("type", "?")
    if chats:
        print("писали из чатов:", ", ".join(f"{k} ({v})" for k, v in chats.items()))
        print("совпадает:", "да" if str(CHAT) in map(str, chats) else "НЕТ")
    else:
        print("сообщений в очереди нет — либо их уже разобрали, либо боту не писали")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    run = {"ask": ask, "apply": apply, "listen": listen,
           "report": report, "weekly": lambda: report(vps=True), "whoami": whoami}.get(cmd)
    if not run:
        sys.exit(__doc__)
    try:
        run()
    except NotSetUp:
        # Пока в секретах нет токена, задача обязана завершаться успехом:
        # иначе она падает каждые двадцать минут и шлёт письма о сбоях.
        print("бот не настроен — TG_TOKEN и TG_CHAT пусты, пропускаю")
        print("publish=0")
