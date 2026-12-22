"""Двусторонняя сверка афиши. Сеть только в collect(), без отправки в Telegram."""
import concurrent.futures
import datetime as dt
import html
import http.client
import json
import re
import urllib.error
import urllib.request
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlsplit

HERE = Path(__file__).resolve().parent
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
DATE = r"(\d{1,2})\s+(" + "|".join(MONTHS) + r")\s+(20\d\d)"
ARTIST = re.compile(r"\b(?:линда|linda)\b", re.I)
ACADEM = "https://academjazzclub.ru/events/"
KARE = "https://kareclub.ru/afisha"
PETTER = "https://petter.su/afisha"
ROLLD = "https://rolld.ru/artist/linda"
YA = "https://afisha.yandex.ru/artist/linda-rus"
TL = "https://www.ticketland.ru/persons/linda-pevica/"
MINSK = "https://hubl.by/minsk/mesta/prime-hall"
VENUES = json.loads((HERE / "venues.json").read_text())
MAX = VENUES["Максимилианс"]


def norm(name):
    return re.sub(r"[^а-яa-z0-9]", "", name.lower().replace("ё", "е"))


def key(city, venue):
    c = norm(city)
    v = norm(venue)
    # У площадки на проспекте Кулиева, 12 в Rolld осталось прежнее название.
    if c == "нальчик" and v.startswith(("доммолодежи", "дкпрофсоюзов", "домкультурыпрофсоюзов")):
        v = "доммолодежи"
    if c == "ессентуки" and "шаляпина" in v:
        v = "залшаляпина"
    for alias, name in (
        ("академ", "академ"), ("автозавод", "рвб"), ("рукивверх", "рвб"),
        ("aurora", "аврора"), ("аврора", "аврора"), ("petter", "petter"),
        ("бериот", "бериот"), ("петтер", "petter"), ("кареклуб", "каре"), ("кремлевск", "кремль"),
        ("люстра", "люстра"), ("lюstra", "люстра"), ("lustra", "люстра"),
        ("abrikos", "абрикос"), ("родня", "родня"), ("palazzo", "palazzo"),
        ("teatro", "teatro"), ("праймхолл", "primehall"), ("максимилианс", "max"),
        ("angar", "ангар"), ("ангар", "ангар"), ("h2o", "h2o"), ("вавилон", "вавилон"),
    ):
        if alias in v:
            v = name
            break
    return {"спб": "санктпетербург", "мск": "москва"}.get(c, c), v


def read(url):
    headers = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"}
    try:
        for attempt in range(2):
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=12) as res:
                page = res.read(7_000_000).decode("utf-8", "replace")
            # На входной странице Rolld ссылка «Открыть страницу» ставит этот флаг.
            if not attempt and urlsplit(url).hostname == "rolld.ru" and "document.cookie='rolld_h=1;" in page:
                headers["Cookie"] = "rolld_h=1"
                continue
            if not page.strip() or "document.cookie='rolld_h=1;" in page:
                return "", "пустая страница"
            return page, ""
    except urllib.error.HTTPError as ex:
        return "", f"HTTP {ex.code}"
    except (OSError, ValueError, http.client.HTTPException):
        return "", "нет ответа"


def pages(urls, workers=6):
    urls = sorted(set(urls))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        return dict(zip(urls, pool.map(read, urls)))


def visible(page):
    page = re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.I | re.S)
    return " ".join(html.unescape(re.sub(r"<[^>]*>", " ", page)).split())


def ru_date(m):
    return dt.date(int(m[3]), MONTHS.index(m[2].lower()) + 1, int(m[1])).isoformat()


def objects(page):
    def walk(o):
        if isinstance(o, list):
            for item in o:
                yield from walk(item)
        elif isinstance(o, dict):
            if o.get("@type") in ("Event", "MusicEvent", "ItemList"):
                yield o
            if "startDate" not in o:
                for v in o.values():
                    yield from walk(v)
    for data in re.findall(r'<script[^>]*application/ld\+json[^>]*>(.*?)</script>', page, re.S | re.I):
        try:
            yield from walk(json.loads(data))
        except (ValueError, RecursionError):
            continue


@dataclass(frozen=True)
class Show:
    date: str
    city: str
    venue: str
    time: str
    source: str
    url: str
    sale: bool = False
    club: bool = False

    @property
    def group(self):
        return self.date, *key(self.city, self.venue)


@dataclass
class Results:
    shows: set = field(default_factory=set)
    checked: set = field(default_factory=set)
    issues: list = field(default_factory=list)
    links: list = field(default_factory=list)
    local: set = field(default_factory=set)

    def verify(self, name, parsed, err="", scope=None):
        if parsed:
            self.checked.add(name)
            if scope:
                self.local.add(key(*scope))
        else:
            self.issues.append(name + " — " + (err or "не удалось прочитать афишу"))


def json_shows(page, source, base):
    cities = dict(re.findall(r'"__typename":"CityPreview","id":"([^"]+)","name":"([^"]+)"', page))
    for obj in objects(page):
        if not obj.get("startDate") or "Cancel" in str(obj.get("eventStatus")):
            continue
        if source == "Hubl" and not ARTIST.search(obj.get("name", "")):
            continue
        place = obj.get("location") or {}
        if not isinstance(place, dict) or not place.get("name"):
            continue
        address = place.get("address")
        for session in obj.get("subEvent") or [obj]:
            if "Cancel" in str(session.get("eventStatus")):
                continue
            start = str(session.get("startDate", ""))
            try:
                dt.date.fromisoformat(start[:10])
            except ValueError:
                continue
            offer = session.get("offers") or {}
            if isinstance(offer, list):
                offer = next((o for o in offer if str(o.get("availability")).endswith("/InStock")), {})
            url = urljoin(base, obj.get("url") or offer.get("url") or base)
            domain = urlsplit(url).hostname or ""
            if urlsplit(url).scheme != "https" or not (domain == urlsplit(base).hostname or
                    (source == "Ticketland" and domain.endswith(".ticketland.ru"))):
                continue
            city = (address.get("addressLocality") if isinstance(address, dict) else
                    cities.get(urlsplit(url).path.split("/")[1]))
            if not city:
                continue
            sale = str(offer.get("availability")).endswith("/InStock") and url != base
            if source == "Rolld":
                sale = str(offer.get("availability")).endswith("/InStock")
            if source == "Яндекс Афиша" and obj.get("endDate", start)[:10] != start[:10]:
                # У резиденций startDate может быть датой первого концерта несколько лет назад.
                subpage, _ = read(url)
                for block in subpage.split('"__typename":"ScheduleSession",')[1:]:
                    m = re.match(r'"date":"(\d{4}-\d\d-\d\d)","datetime":"\1T(\d\d:\d\d)', block)
                    if m:
                        yield Show(m[1], city, place["name"], m[2], source, url,
                                   '"saleStatus":"available"' in block.split('"hallName"')[0][:900])
                continue
            yield Show(start[:10], city, place["name"], start[11:16], source, url, sale)


def rolld(page, result):
    urls = {i.get("url", "") for o in objects(page) if o.get("@type") == "ItemList"
            for i in o.get("itemListElement", []) if i.get("url", "").startswith("https://rolld.ru/event/")}
    found = list(json_shows(page, "Rolld", ROLLD))
    failed = 0
    for url, (body, err) in pages(urls, 4).items():
        items = list(json_shows(body, "Rolld", url))
        if not items:
            failed += 1
        found.extend(items)
    result.shows.update(found)
    if failed:
        result.issues.append(f"Rolld — не прочитано карточек {failed} из {len(urls)}")
    return bool(found)


def academ(page, result):
    paths = re.findall(r'<a\s+href="(/events/\d+/)">\s*<img [^>]+alt="Фото афиши ЛИНДА\b', page, re.I)
    for url, (detail, err) in pages(urljoin(ACADEM, path) for path in paths).items():
        m = re.search(r'<title[^>]*>[^<]*Линда[^<]*?' + DATE + r' (\d\d:\d\d)', detail, re.I)
        if m:
            result.shows.add(Show(ru_date(m), "Москва", "Академ Джаз Клуб", m[4],
                                  "Академ", url, 'data-unifd-performance-id="' in detail, True))
        else:
            result.issues.append("Академ " + urlsplit(url).path + " — " + (err or "нет даты"))
    return 'Фото афиши' in page and (bool(paths) or not re.search("Фото афиши ЛИНДА", page, re.I))


def kare(page, result, today):
    cards = page.split('field="li_title__')[1:]
    for card in cards:
        m = re.search(r'>\s*Линда,?\s+(\d{1,2})\s+([а-я]+)(?:\s+(20\d\d))?\s*<', card[:150], re.I)
        if not m or m[2].lower() not in MONTHS:
            continue
        month = MONTHS.index(m[2].lower()) + 1
        day = int(m[1])
        year = int(m[3]) if m[3] else today.year + ((month, day) < (today.month, today.day))
        date = dt.date(year, month, day).isoformat()
        # Без года у клуба просим независимое подтверждение точной даты.
        if not m[3] and not any(s.group == (date, *key("Солнечногорск","Каре-Клуб")) for s in result.shows):
            result.issues.append("Каре-Клуб — проверьте год концерта " + m[1] + " " + m[2])
            continue
        sale = '#ticketscloud:event=' in card and "купить билет" in card.lower()
        result.shows.add(Show(date, "Солнечногорск", "Каре-Клуб", "", "Каре-Клуб", KARE, sale, True))
    return bool(cards)


def maximilians(city, root, page, result):
    urls = {urljoin(root, p) for p in re.findall(r'href="([^"]*/linda[^"/]*/)"', page)
            if urljoin(root, p).startswith(root)}
    for url, (body, err) in pages(urls).items():
        m = re.search(r'og:title" content="' + DATE + r' [–—-] Линда', html.unescape(body).replace("\xa0", " "), re.I)
        if not m:
            result.issues.append(city + " — " + (err or "нет даты на странице клуба"))
            continue
        t = re.search(r'Начало концерта в (\d\d:\d\d)', visible(body))
        sale = re.search(r'https://go\.maximilians\.ru/[a-z]+\?event=\d+', body)
        result.shows.add(Show(ru_date(m), city, "Максимилианс", t[1] if t else "",
                              "Максимилианс", url, bool(sale), True))
    return "Начало концерта" in page or "Начало в " in visible(page) or bool(urls)


def label(e):
    return " · ".join(filter(None, (dt.date.fromisoformat(e["date"]).strftime("%d.%m.%Y"),
                                    e["city"], e.get("venue"))))


def direct(events, result, petter):
    # Проверяем и точную ссылку с кнопки, и отдельную карточку площадки.
    urls = defaultdict(list)
    for e in events:
        for url in {e.get("ticketUrl"), e.get("venuePage")} - {None, "", KARE}:
            if url.startswith("https://wa.me/"):
                continue
            if url.startswith(ACADEM) and any(s.url == url and s.date == e["date"] for s in result.shows):
                continue
            if url.startswith("https://iframeab-pre2535.intickets.ru/seance/"):
                if petter and url.rstrip("/") not in petter:
                    result.links.append(label(e) + " — сеанса нет у Petter")
                continue
            urls[url].append(e)
    for url, (page, err) in pages(urls).items():
        txt = visible(page)
        for e in urls[url]:
            # В зале Кассы.ру заголовок появляется после загрузки JS, а событие уже есть в JSON-LD.
            structured = any(
                str(o.get("startDate", ""))[:10] == e["date"] and ARTIST.search(str(o.get("name", "")))
                for o in objects(page))
            if err or (not structured and not ARTIST.search(txt)):
                result.links.append(label(e) + " — " + (err or "не удалось прочитать карточку"))
                continue
            when = dt.date.fromisoformat(e["date"])
            pattern = rf'\b0?{when.day} {MONTHS[when.month-1]} {when.year}\b'
            date_ok = structured or re.search(pattern, txt, re.I)
            if not date_ok:
                partial = rf'\b0?{when.day} {MONTHS[when.month-1]}\b(?! 20\d\d)'
                if not re.search(partial, txt, re.I):
                    result.links.append(label(e) + " — проверьте дату по ссылке")
                continue
            m = re.search(r'Начало(?: концерта| выступления)?[\s:—–-]*(?:в )?(\d\d:\d\d)', txt, re.I)
            if not m:
                m = re.search(pattern + r'[ ,·—-]+(\d\d:\d\d)', txt, re.I)
            if "maximilians.ru" in url:
                # На странице брони указывают сбор гостей, на странице клуба — начало.
                if "go.maximilians.ru" in url:
                    continue
            result.shows.add(Show(e["date"], e["city"], e.get("venue",""), m[1] if m else "",
                                  urlsplit(url).hostname, url, False, e.get("source") in ("venue","promoter")))


def collect(events, today):
    result = Results()
    feeds = {TL: "Ticketland", YA: "Яндекс Афиша", MINSK: "Hubl", ROLLD: "Rolld",
             ACADEM: "Академ", KARE: "Каре-Клуб", PETTER: "Petter"}
    feeds.update({root+"afisha/": "Максимилианс · " + city for city, root in MAX.items()})
    sources = pages(feeds)
    sessions = set()
    for url, name in feeds.items():
        page, err = sources[url]
        scope = None
        try:
            if url == ROLLD:
                parsed = rolld(page, result)
            elif url in (YA, TL, MINSK):
                found = list(json_shows(page, name, url))
                result.shows.update(found)
                parsed = bool(found)
                if url == MINSK:
                    scope = ("Минск", "Prime Hall")
                    parsed = any(o.get("startDate") for o in objects(page))
            elif url == ACADEM:
                scope = ("Москва", "Академ Джаз Клуб")
                parsed = academ(page, result)
            elif url == KARE:
                scope = ("Солнечногорск","Каре-Клуб")
                parsed = kare(page, result, today)
            elif url == PETTER:
                for card in re.split(r'Линда</span>', html.unescape(page), flags=re.I)[1:]:
                    link = re.search(r'https://iframeab-pre2535\.intickets\.ru/seance/\d+', card[:5300])
                    if link:
                        sessions.add(link[0])
                parsed = bool(sessions)
            else:
                city = name.split(" · ")[1]
                scope = (city, "Максимилианс")
                parsed = maximilians(city, MAX[city], page, result)
            result.verify(name, parsed, err, scope)
        except (ValueError, KeyError, TypeError, IndexError, AttributeError) as ex:
            result.issues.append(name + " — изменился формат (" + type(ex).__name__ + ")")
    direct(events, result, sessions)
    result.shows = {s for s in result.shows if s.date >= today.isoformat()}
    return result


def preferred(items):
    def priority(show):
        order = ["Ticketland", "Hubl", "Яндекс Афиша", "Rolld"]
        return (not show.club, not show.sale, order.index(show.source) if show.source in order else -1, show.url)
    return min(items, key=priority)


def link(s):
    return f'<a href="{html.escape(s.url, quote=True)}">{html.escape(s.source)}</a>'


def comparison(data, result, today):
    """Сгруппировать по дате, городу и залу, затем разобрать отдельные сеансы."""
    ours, other = defaultdict(list), defaultdict(list)
    for e in data["events"]:
        if e["date"] >= today.isoformat():
            ours[e["date"], *key(e["city"], e.get("venue", ""))].append(e)
    for s in result.shows:
        if s.date >= today.isoformat():
            other[s.group].append(s)
    # Когда на сайте известны только дата и город, сопоставляем единственную
    # площадку. При нескольких вариантах оставляем расхождение для проверки.
    for group in list(ours):
        if group[2] or len(ours[group]) != 1:
            continue
        candidates = [k for k in other if k[:2] == group[:2]]
        if len(candidates) != 1 or sum(len(v) for k, v in ours.items() if k[:2] == group[:2]) != 1:
            continue
        candidate = candidates[0]
        if any(i["date"] == group[0] and key(i["city"], i.get("venue", ""))[0] == group[1]
               for i in data.get("ignored", [])):
            continue
        ours[candidate] = ours.pop(group)
    missing, extra, verify, unknown, soon, proposals = [], [], [], [], [], []
    general = bool(result.checked.intersection({"Ticketland", "Rolld", "Яндекс Афиша"}))
    for group, events in sorted(ours.items()):
        shows = other.get(group, [])
        for e in events:
            title = html.escape(label(e))
            when = e.get("time")
            if len(events) > 1:
                title += " " + (when or "")
            exact = [s for s in shows if s.time == when and when]
            # Не приписывать второй сеанс тому же концерту только по дате.
            matches = exact if len(events) > 1 else shows
            if not matches:
                checked = general or group[1:] in result.local
                if city_scope := {"primehall": "Hubl", "каре": "Каре-Клуб", "академ": "Академ"}.get(group[2]):
                    checked = city_scope in result.checked
                if any(label(e) in problem for problem in result.links) or not checked or (
                        e.get("ticketUrl","").startswith("https://wa.me/")):
                    unknown.append(title)
                elif shows and not any(s.time for s in shows):
                    unknown.append(title + " — источник не указал сеанс")
                else:
                    missing.append(title)
            elif when:
                times = [s for s in matches if s.time and s.time != e.get("doors")]
                club_times = [s for s in times if s.club]
                if (club_times or times) and not any(s.time == when for s in (club_times or times)):
                    s = preferred(club_times or times)
                    verify.append(f"{title} — у нас {when}, {link(s)} {s.time}")
            if e.get("ticketUrl") or e.get("status") == "on_sale":
                continue
            sales = [s for s in matches if s.sale and (not when or not s.time or s.time == when)]
            if not when and len({s.time for s in sales if s.time}) > 1:
                verify.append(title + " — в продаже несколько сеансов, уточните время")
            elif sales:
                proposals.append((e, preferred(sales)))
            elif matches:
                soon.append(title)

    for group, shows in sorted(other.items()):
        date, city, venue = group
        events = ours.get(group, [])
        by_source = defaultdict(set)
        for s in shows:
            if s.time:
                by_source[s.source].add(s.time)
        if events:
            # Новым считаем второй сеанс только если источник перечислил оба.
            known = {e.get("time") for e in events}
            times = {t for seq in by_source.values() if seq & known for t in seq - known}
            for t in sorted(times):
                if t not in {e.get("doors") for e in events}:
                    s = preferred([s for s in shows if s.time == t])
                    extra.append(f"{html.escape(label(events[0]))} {t} · {link(s)}")
            continue
        if any(e["date"] == date and key(e["city"], e.get("venue",""))[0] == city and
               (not e.get("venue") or key(e["city"], e["venue"])[1] == venue)
               for e in data.get("ignored", [])):
            continue
        existing = [e for k, entries in ours.items() if k[0] == date for e in entries]
        same_place = [e for k, entries in ours.items() if k[1:] == group[1:] for e in entries]
        multi = max(by_source.values(), key=len, default=set())
        for t in sorted(multi) if len(multi) > 1 else [""]:
            batch = [s for s in shows if not t or s.time == t]
            s = preferred(batch)
            title = label(dict(date=date, city=s.city, venue=s.venue))
            time = t or s.time or next((x.time for x in batch if x.time), "")
            row = html.escape((title + " " + time).strip()) + " · " + link(s)
            if existing:
                verify.append(row + " — у нас " + html.escape(existing[0]["city"] + " · " + existing[0].get("venue","")))
            elif not any(x.club or x.sale for x in batch) and same_place:
                verify.append(row + " — без продажи, у нас " +
                              ", ".join(dt.date.fromisoformat(e["date"]).strftime("%d.%m") for e in same_place))
            else:
                extra.append(row)

    lines = ["<b>Сверка афиши · " + today.strftime("%d.%m.%Y") + "</b>",
             f"У нас концертов — {sum(map(len, ours.values()))}. Прочитано афиш — {len(result.checked)}."]
    for name, rows in [
        ("Есть у нас, не нашёл в проверенных афишах", missing),
        ("Нашёл в других афишах, у нас нет", extra),
        ("Нужно уточнить", verify),
        ("Есть анонс, продажу не нашёл", soon),
        ("Не удалось подтвердить концерт", unknown),
        ("Не удалось проверить ссылки", [html.escape(x) for x in dict.fromkeys(result.links)]),
        ("Проблемы с источниками", [html.escape(x) for x in result.issues]),
    ]:
        if rows:
            lines.append("\n<b>" + name + "</b>")
            lines.extend("· " + r for r in rows)
    if not any((missing, extra, verify, unknown, result.issues, result.links)) and result.checked:
        lines.append("Расхождений по датам в проверенных афишах нет.")
    if proposals:
        lines.append(f"Нашёл ссылки на билеты — {len(proposals)}. Пришлю их отдельно.")
    return lines, proposals


def review(data, today):
    events = [e for e in data["events"] if e["date"] >= today.isoformat()]
    return comparison(data, collect(events, today), today)


if __name__ == "__main__":
    today = dt.datetime.now(dt.timezone(dt.timedelta(hours=3))).date()
    lines, proposals = review(json.loads((HERE / "tour.json").read_text()), today)
    print("\n".join(lines))
    for e, show in proposals:
        print("Добавить билеты?", label(e), show.url)
