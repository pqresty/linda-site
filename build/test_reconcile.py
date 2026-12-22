"""Проверки без доступа к сети и боевому Telegram."""
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock

import reconcile as r
import watch as w

NOW = dt.datetime(2026, 12, 21, 10, tzinfo=w.MSK)
SHOW = r.Show("2027-02-27", "Солнечногорск", "Каре-Клуб", "20:00",
              "Ticketland", "https://www.ticketland.ru/kluby/kare-klub/linda-5/", True)
EVENT = dict(id="sol", date=SHOW.date, city=SHOW.city, venue=SHOW.venue, status="not_on_sale")
CARD = ('<div field="li_title__1">Линда, 27 февраля</div>'
        '<a href="#ticketscloud:event=123">Купить билеты</a>')


def check(result, events=(EVENT,), ignored=()):
    lines, offers = r.comparison({"events": events, "ignored": ignored}, result, NOW.date())
    return "\n".join(lines), offers


class Comparison(unittest.TestCase):
    def test_march_venues(self):
        for city, name, alias in (
            ("Нальчик", "Дом молодёжи", "ДК профсоюзов «Эльбрус»"),
            ("Нальчик", "Дом молодёжи", "Дом молодёжи (ex. Дом культуры профсоюзов)"),
            ("Ессентуки", "Зал им. Ф. И. Шаляпина", "КЗ им. Ф.И. Шаляпина"),
        ):
            self.assertEqual(r.key(city, name), r.key(city, alias))

    def test_ticket_hall_with_only_structured_data(self):
        event = dict(EVENT, ticketUrl="https://example.org/hall/")
        for name, date, valid in (("Линда", EVENT["date"], True),
                                  ("Другой артист", EVENT["date"], False),
                                  ("Линда", "2027-01-01", False)):
            obj = {"@type": "MusicEvent", "name": name, "startDate": date + "T19:00:00+03:00"}
            page = '<script type="application/ld+json">' + json.dumps(obj) + '</script>'
            result = r.Results()
            with patch.object(r, "pages", return_value={event["ticketUrl"]: (page, "")}):
                r.direct([event], result, set())
            self.assertEqual(bool(result.shows), valid)
            self.assertEqual(bool(result.links), not valid)

    def test_no_venue_yet(self):
        event = {k:v for k,v in EVENT.items() if k != "venue"}
        result = r.Results(shows={SHOW}, checked={"Ticketland"})
        text, offers = check(result, [event])
        self.assertNotIn("у нас нет", text)
        self.assertEqual(offers, [(event, SHOW)])
        message, _ = w.ticket_proposal(event, SHOW, NOW.date())
        self.assertIn(SHOW.venue, message)
        self.assertIn(SHOW.time, message)
        self.assertFalse(check(result, [event], [EVENT])[1])
        result.shows.add(r.Show(SHOW.date, SHOW.city, "Другой зал", SHOW.time,
                                "Ticketland", SHOW.url, True))
        self.assertFalse(check(result, [event])[1])

    def test_prefer_club(self):
        found = r.Results(shows={SHOW})
        r.kare(CARD, found, NOW.date())
        self.assertEqual(check(found)[1][0][1].url, r.KARE)
        self.assertEqual(check(found, [dict(EVENT, ticketUrl=r.KARE, status="on_sale")])[1], [])

    def test_no_neighbor_link_or_unverified_year(self):
        found = r.Results(shows={SHOW})
        r.kare(CARD.replace("<a", '<div field="li_title__2">Кино</div><a'), found, NOW.date())
        self.assertEqual(check(found)[1][0][1], SHOW)
        found = r.Results()
        r.kare(CARD, found, NOW.date())
        self.assertFalse(found.shows)

    def test_no_false_absence(self):
        result = r.Results()
        result.verify("Rolld", False, "HTTP 403")
        text, actions = check(result)
        self.assertIn("Не удалось подтвердить", text)
        self.assertNotIn("Есть у нас", text)
        self.assertIn("403", text)
        self.assertFalse(actions)

    def test_both_directions_and_ignored(self):
        result = r.Results(checked={"Rolld", "Hubl"}, shows={SHOW})
        text, _ = check(result, [dict(EVENT, city="Минск", venue="Prime Hall", date="2027-03-20")])
        self.assertIn("Есть у нас", text)
        self.assertIn("у нас нет", text)
        self.assertNotIn("Солнечногорск", check(result, [], [EVENT])[0])

    def test_sessions(self):
        sessions = [{"startDate": "2027-01-07T" + t + ":00",
                     "offers": {"availability": "https://schema.org/InStock"}} for t in ("16:00", "20:00")]
        data = {"@type": "Event", "location": {"name": "Академ Джаз Клуб",
                "address": {"addressLocality": "Москва"}}, "url": r.TL + "show/",
                "startDate": sessions[0]["startDate"], "subEvent": sessions}
        page = '<script type="application/ld+json">' + json.dumps(data) + '</script>'
        result = r.Results(shows=set(r.json_shows(page, "Ticketland", r.TL)))
        self.assertEqual(len(result.shows), 2)
        events = [dict(EVENT, date="2027-01-07", city="Москва", venue="Академ", time=t)
                  for t in ("16:00", "20:00")]
        self.assertIn("20:00", check(result, events[:1])[0])
        text, actions = check(result, events)
        self.assertNotIn("у нас нет", text)
        self.assertEqual(len(actions), 2)
        self.assertTrue(all(e["time"] == show.time for e, show in actions))

    def test_long_report(self):
        lines = [f'<a href="https://example.org/{n}">Билеты</a>' for n in range(500)]
        parts = list(w.chunks(lines))
        self.assertLessEqual(max(map(len, parts)), 4096)
        self.assertEqual("\n".join(parts), "\n".join(lines))


class Telegram(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name)
        self.enterContext(patch.object(Path, "home", return_value=home))
        self.enterContext(patch.multiple(w, CHAT="1", TOKEN="fake", TOUR=home/"tour",
                                        DONE=home/"done", PENDING=home/"pending",
                                        msk=Mock(return_value=NOW)))
        self.event = dict(EVENT)
        w.TOUR.write_text(json.dumps({"events": [self.event]}))
        self.show = r.Show(SHOW.date, SHOW.city, SHOW.venue, "", "Каре-Клуб", r.KARE, True, True)
        _, params = w.ticket_proposal(self.event, self.show, NOW.date())
        self.code = json.loads(params["reply_markup"])["inline_keyboard"][0][0]["callback_data"]
        self.assertLessEqual(len(("skip:" + self.code).encode()), 64)

    def press(self, code, chat=1, url=r.KARE):
        message = {"message_id": 11, "chat": {"id": chat}, "entities": [{"type":"text_link", "url":url}]}
        cq = {"message": message, "id":"a", "data":code}
        calls = []
        def fake(method, **params):
            calls.append(method)
            if method == "getUpdates" and "offset" not in params:
                return [{"update_id": 1, "callback_query": cq}]
        with patch.object(w, "tg", fake):
            published = w.once(persist=lambda: calls.append("saved"))
        if published:
            self.assertLess(calls.index("saved"), calls.index("sendMessage"))
        return published

    def test_accept_once(self):
        self.assertTrue(self.press(self.code))
        self.assertEqual(w.events(), [dict(EVENT, ticketUrl=r.KARE, status="on_sale", source="venue")])
        self.assertFalse(self.press(self.code))

    def test_skip_wrong_chat_tampered_expired(self):
        self.assertFalse(self.press("skip:"+self.code))
        self.assertFalse(self.press(self.code, chat=2))
        self.assertFalse(self.press(self.code, url="https://example.org/"))
        w.msk.return_value = NOW + dt.timedelta(days=7)
        self.assertFalse(self.press(self.code))
        self.assertEqual(w.events(), [EVENT])

    def test_manual_edit(self):
        self.event.update(ticketUrl="https://example.org/", status="on_sale")
        w.TOUR.write_text(json.dumps({"events":[self.event]}))
        self.assertFalse(self.press(self.code))
        self.assertEqual(w.events(), [self.event])

    def test_weekly_once_with_retry(self):
        with patch.object(w, "weekly_messages", return_value=[("part1", {}), ("part2", {})]), \
             patch.object(w, "say", side_effect=[{}, OSError("down"), {}]) as send:
            w.msk.return_value = NOW - dt.timedelta(minutes=1)
            w.report(True)
            send.assert_not_called()
            w.msk.return_value = NOW
            with self.assertRaises(OSError):
                w.report(True)
            w.report(True)
            w.report(True)
            self.assertEqual([x.args[0] for x in send.call_args_list], ["part1", "part2", "part2"])


if __name__ == "__main__":
    unittest.main()
