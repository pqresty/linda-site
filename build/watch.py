#!/usr/bin/env python3
"""Утренний присмотр за афишей. Работает на серверах GitHub, не на Маке.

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
import datetime, json, os, pathlib, subprocess, sys, time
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


def once(wait=0, detail=False):
    """Разбирает чат: ответ на заданный вопрос и всё остальное — в почтовый ящик.

    Печатает publish=1, если сайт надо перевыложить.

    От повторов защищает только подтверждённый телеграму offset: он живёт на
    стороне телеграма и переживает что угодно. Отметка времени в файле ящика
    для этого не годится — она уже дважды подвела: сначала файл не сохранился,
    и бот четырежды отрапортовал об одном письме, а потом фильтр «новее
    записанного» молча съел письмо, отправленное секундой раньше другого.

    На вопрос «убрать?» отвечают только кнопки под самим сообщением — любой
    текст, что бы в нём ни было написано, всегда уходит в ящик как есть.
    Кнопка проверяется по номеру сообщения, к которому приклеена: нажатие на
    вопрос, который уже не тот, что ждём (ответили раньше, спросили заново),
    ни на что не влияет."""
    p = json.loads(PENDING.read_text(encoding="utf-8")) if PENDING.exists() else None

    verdict, letters, last_id = None, [], 0
    for u in tg("getUpdates", timeout=wait,
                allowed_updates='["message","callback_query"]'):
        last_id = max(last_id, u.get("update_id", 0))

        cq = u.get("callback_query")
        if cq:
            if str(cq.get("message", {}).get("chat", {}).get("id")) != str(CHAT):
                continue
            current = bool(p) and cq.get("message", {}).get("message_id") == p.get("msg_id")
            try:
                tg("answerCallbackQuery", callback_query_id=cq["id"],
                   **({} if current else {"text": "Этот вопрос уже не актуален"}))
            except SystemExit as error:
                # GitHub может получить нажатие после истечения срока ответа
                # на всплывающее уведомление. Само нажатие ещё можно обработать.
                if "query is too old" not in str(error).lower():
                    raise
                print("кнопку нажали раньше, чем GitHub начал опрос")
            if current:
                clear_keyboard(p["msg_id"])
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
        # Никаких «только то, что новее записанного»: такой фильтр однажды
        # молча съел письмо, отправленное на несколько секунд раньше другого,
        # уже попавшего в ящик. От повторов защищает подтверждённый offset —
        # телеграм одно и то же дважды не отдаёт, и этого достаточно.
        if t:
            letters.append({"at": m.get("date", 0), "text": t})

    # Говорим телеграму, докуда разобрали. Всё до этого номера он больше не
    # отдаст — даже если наш файл состояния потеряется.
    if last_id:
        tg("getUpdates", offset=last_id + 1, limit=1, timeout=0)

    if letters:
        with INBOX.open("a", encoding="utf-8") as f:
            for l in letters:
                f.write(json.dumps(l, ensure_ascii=False) + "\n")
        n = len(letters)
        say(("Записал." if n == 1 else
             f"Записал, {n} {plural(n, 'письмо', 'письма', 'писем')}.")
            + " Разберу, когда сядем за сайт — покажу, что поменяю, "
              "и выложу после твоего слова.")
        print(f"в ящик легло {len(letters)}")

    if verdict is None:
        return (False, bool(letters)) if detail else False

    PENDING.unlink()
    if not verdict:
        say("Хорошо, оставляю как есть. Спрошу снова, когда появится ещё одна прошедшая дата.")
        print("сказано «нет»")
        return (False, bool(letters)) if detail else False

    # Вычёркиваем даты из самих данных. Сборка их и так не показывает, но в
    # tour.json они остаются — и тогда вопрос про них приходил бы каждое утро
    # до скончания века. История не теряется: она в истории репозитория.
    d = json.loads(TOUR.read_text(encoding="utf-8"))
    ids   = set(p.get("ids") or [])
    dates = set(p.get("dates") or [])
    keep  = (lambda e: e["id"] not in ids) if ids else (lambda e: e["date"] not in dates)
    before = len(d["events"])
    d["events"] = [e for e in d["events"] if keep(e)]
    TOUR.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"вычеркнуто из данных: {before - len(d['events'])}")

    subprocess.run([sys.executable, str(HERE / "site.py"), "build"], check=True)
    subprocess.run([sys.executable, str(HERE / "deploy.py")],        check=True)
    say("Убрал " + ", ".join(human(x) for x in p["dates"]) + ". Сайт обновлён.")
    return (True, bool(letters)) if detail else True


# ------------------------------------------------------------------- сводка
def report():
    """Раз в неделю: чего у нас нет в афише и что перестало работать.

    С понедельника, 10:00 по Москве. Если отправка не удалась,
    повторяем при следующем запуске на той же неделе."""
    now = msk()
    if now.weekday() == 0 and now.hour < 10:
        print(f"не время для сводки ({now:%a %H:%M} мск)"); return
    week = f"{now.isocalendar().year}-{now.isocalendar().week}"
    if done_read().get("report") == week:
        print("сводка на этой неделе уже была"); return

    out = []
    for script, cmd, title in (("site.py", "scan",  "Сверка с чужой афишей"),
                               ("site.py", "times", "Время начала"),
                               ("site.py", "check", "Проверка ссылок"),
                               ("dns.py",  "check", "Зона DNS")):
        r = subprocess.run([sys.executable, str(HERE / script), cmd],
                           capture_output=True, text=True)
        body = (r.stdout or r.stderr).strip()
        if script == "site.py" and cmd == "check" and "БИТАЯ" not in body:
            body = "все ссылки живые"
        if cmd == "times":
            # «не удалось сверить» в сводке не нужно: там площадки, которые
            # времени вовсе не публикуют, и список не меняется неделями.
            body = body.split("не удалось сверить")[0].strip() or "время везде совпадает"
        out.append(f"<b>{title}</b>\n<pre>{escape(body[:1500], quote=False)}</pre>")

    soon = [e for e in events() if e["status"] != "on_sale"]
    if soon:
        out.append("<b>Ещё без билетов</b>\n" + "\n".join(
            escape(f'· {human(e["date"])} — {e["city"]}' +
                   (f' · {e["venue"]}' if e.get("venue") else ""), quote=False)
            for e in soon))
    say("\n\n".join(out))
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
           "report": report, "whoami": whoami}.get(cmd)
    if not run:
        sys.exit(__doc__)
    try:
        run()
    except NotSetUp:
        # Пока в секретах нет токена, задача обязана завершаться успехом:
        # иначе она падает каждые двадцать минут и шлёт письма о сбоях.
        print("бот не настроен — TG_TOKEN и TG_CHAT пусты, пропускаю")
        print("publish=0")
