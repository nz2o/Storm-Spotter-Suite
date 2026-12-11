"""Scheduled and recurring nets, and the Net Manager role (owner request 2026-12-08)."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth.models import Group

from apps.nets import access, schedules
from apps.nets.models import Net, NetSchedule, NetType

from .test_nets import office, person  # noqa: F401  (fixture)

pytestmark = pytest.mark.django_db
CHI = ZoneInfo("America/Chicago")


def make(**kw):
    defaults = dict(
        name="Tuesday net", net_type=NetType.objects.get(code="check_in"),
        start_date=date(2026, 12, 1), start_time=time(19, 30), time_zone="America/Chicago",
    )  # fmt: skip
    defaults.update(kw)
    return NetSchedule.objects.create(**defaults)


def local(when):
    return when.astimezone(CHI).strftime("%a %Y-%m-%d %H:%M")


def span(s, start, days):
    a = datetime(*start, tzinfo=CHI)
    return [local(x) for x in schedules.occurrences(s, a, a + timedelta(days=days))]


def test_weekly_keeps_wall_time_across_dst():
    s = make(recurrence="weekly", weekdays=[1, 3], start_date=date(2027, 3, 1))
    got = span(s, (2027, 3, 8), 10)
    assert got == ["Tue 2027-03-09 19:30", "Thu 2027-03-11 19:30", "Tue 2027-03-16 19:30"]
    assert schedules.describe(s) == "Tuesdays and Thursdays at 19:30 CST"


def test_once_daily_and_end_date():
    once = make()
    assert span(once, (2026, 11, 30), 5) == ["Tue 2026-12-01 19:30"]
    daily = make(recurrence="daily", ends_on=date(2026, 12, 3))
    assert span(daily, (2026, 11, 30), 10) == [
        "Tue 2026-12-01 19:30", "Wed 2026-12-02 19:30", "Thu 2026-12-03 19:30",
    ]  # fmt: skip


def test_monthly_by_date_and_weekday():
    by_date = make(recurrence="monthly_date", start_date=date(2027, 1, 31))
    assert span(by_date, (2027, 1, 1), 95) == [
        "Sun 2027-01-31 19:30", "Sun 2027-02-28 19:30", "Wed 2027-03-31 19:30",
    ]  # fmt: skip
    second_thu = make(recurrence="monthly_weekday", start_date=date(2026, 12, 10))
    assert span(second_thu, (2026, 12, 1), 80) == [
        "Thu 2026-12-10 19:30", "Thu 2027-01-14 19:30", "Thu 2027-02-11 19:30",
    ]  # fmt: skip
    assert schedules.describe(second_thu).startswith("The 2nd Thursday of each month")
    last_sat = make(recurrence="monthly_weekday", start_date=date(2026, 12, 26), month_week=-1)
    assert span(last_sat, (2026, 12, 1), 62) == ["Sat 2026-12-26 19:30", "Sat 2027-01-30 19:30"]


def test_opens_on_standby_at_start(office):  # noqa: F811
    ncs = person("ncs", "K4NCS", role=True)
    s = make(at_start="standby", ncs=ncs, ncs_callsign="K4NCS", start_date=date(2026, 12, 8))
    s.offices.set([office])
    start = datetime(2026, 12, 8, 19, 30, tzinfo=CHI)
    assert schedules.run(now=start - timedelta(minutes=1)) == []
    done = schedules.run(now=start + timedelta(seconds=20))
    net = Net.objects.get()
    assert done == [("opened", s.pk, net)]
    assert net.is_standby and net.schedule == s and net.current_shift().callsign == "K4NCS"
    assert schedules.run(now=start + timedelta(minutes=1)) == []  # once
    Net.objects.filter(pk=net.pk).update(activated_at=start)  # as if opened then
    later = start + timedelta(minutes=5)
    assert all(row[1] != s for row in schedules.upcoming(now=later, days=1))  # opened: done
    s.refresh_from_db()
    assert s.last_opened_for == start and s.last_error == ""


def test_open_skipped_when_another_net_is_open(office):  # noqa: F811
    from apps.nets import service

    service.activate(person("other", "K4OTH", role=True), "Other", [office])
    s = make(
        at_start="standby", ncs=person("ncs", "K4NCS", role=True), start_date=date(2026, 12, 8)
    )
    schedules.run(now=datetime(2026, 12, 8, 19, 31, tzinfo=CHI))
    s.refresh_from_db()
    assert Net.objects.count() == 1 and "same organization was open" in s.last_error


def test_slack_reminder(monkeypatch):
    from apps.slack import relay
    from apps.slack.models import RelayStream

    sent = []

    class Bot:
        channel = "C1"

        def post(self, channel, text, blocks):
            sent.append((channel, text))

    monkeypatch.setattr(relay, "_transport", lambda stream, config: ("bot", Bot()))
    make(remind_minutes=15, remind_stream=RelayStream.objects.first(),
             ncs_callsign="K4NCS", start_date=date(2026, 12, 8))  # fmt: skip
    schedules.run(now=datetime(2026, 12, 8, 19, 15, 10, tzinfo=CHI))
    schedules.run(now=datetime(2026, 12, 8, 19, 16, tzinfo=CHI))
    assert len(sent) == 1 and "*Tuesday net*" in sent[0][1] and "19:30 CST" in sent[0][1]
    assert "NCS K4NCS" in sent[0][1]
    s = NetSchedule.objects.get()
    assert f"/net/join/?schedule={s.pk}|Join the net>" in sent[0][1]


def test_who_may_schedule():
    nc = person("nc", "K4NC", role=True)
    plain = person("plain", "K4PLN")
    assert access.can_schedule(nc) and not access.can_schedule(plain)
    manager = person("mgr", "K4MGR")
    manager.groups.add(Group.objects.get(name="net_manager"))
    assert access.can_schedule(manager) and access.has_role(manager)  # also net control
    assert not access.can_schedule(nc)  # there's a Net Manager now


def test_schedule_pages_and_prefill(client, office):  # noqa: F811
    nc = person("nc", "K4NC", role=True)
    client.force_login(person("plain", "K4PLN"))
    assert client.get("/net/schedules/").status_code == 403
    client.force_login(nc)
    weekly = {
        "name": "Tuesday net", "service": "amateur",
        "net_type": NetType.objects.get(code="check_in").pk, "ncs_who": "k4nc",
        "start_date": "2026-12-01", "start_time": "19:30", "duration_minutes": "60",
        "time_zone": "America/Chicago", "recurrence": "weekly", "weekdays": ["1"],
        "at_start": "standby", "offices": ["BMX"], "is_active": "on",
    }  # fmt: skip
    response = client.post("/net/schedules/new/", weekly)
    assert response.status_code == 302, response.content.decode()[:2000]
    s = NetSchedule.objects.get()
    assert (s.ncs, s.ncs_callsign, s.weekdays) == (nc, "K4NC", [1])
    assert "Tuesdays at 19:30" in client.get("/net/schedules/").content.decode()
    bad = dict(weekly, ncs_who="", name="No NCS")
    assert "needs a planned NCS" in client.post("/net/schedules/new/", bad).content.decode()
    page = client.get(f"/net/?schedule={s.pk}").content.decode()
    assert "From the schedule" in page and 'value="Tuesday net"' in page
    assert f'name="schedule" value="{s.pk}"' in page


def test_due_net_opens_waiting_for_ncs_and_is_taken(client, office):  # noqa: F811
    from .test_net_views import act

    s = make(start_date=date(2026, 12, 8))  # default: open waiting for an NCS
    s.offices.set([office])
    start = datetime(2026, 12, 8, 19, 30, tzinfo=CHI)
    schedules.run(now=start + timedelta(seconds=30))
    net = Net.objects.get()
    assert net.is_waiting and net.is_open and net.current_shift() is None and net.schedule == s
    assert "waiting for an NCS" in net.log.get(kind="activated").text
    plain = person("plain", "K4PLN")  # can't start a net without a warning (default rule)
    assert not access.can_take_over(plain, net)
    nc = person("nc", "K4NC", role=True)
    assert access.can_take_over(nc, net)
    client.force_login(nc)
    page = client.get(f"/net/{net.pk}/").content.decode()
    assert "WAITING FOR NCS" in page and "Take NCS" in page
    assert "WAITING FOR NCS" in client.get("/net/").content.decode()
    act(client, net, "take_over", acting_as="K4NC")
    net.refresh_from_db()
    shift = net.current_shift()
    assert net.is_active and (shift.user, shift.callsign, shift.how) == (nc, "K4NC", "claimed")
    assert net.log.first().text == "K4NC took NCS. Net active."


def test_standby_falls_back_to_waiting(office):  # noqa: F811
    s = make(at_start="standby", ncs=person("nocall", None), start_date=date(2026, 12, 8))
    schedules.run(now=datetime(2026, 12, 8, 19, 30, 30, tzinfo=CHI))
    s.refresh_from_db()
    assert Net.objects.get().is_waiting and "Opened waiting for an NCS" in s.last_error


def test_unclaimed_net_cancelled_at_its_end(office):  # noqa: F811
    s = make(start_date=date(2026, 12, 8), duration_minutes=30)
    start = datetime(2026, 12, 8, 19, 30, tzinfo=CHI)
    schedules.run(now=start + timedelta(seconds=5))
    net = Net.objects.get()
    Net.objects.filter(pk=net.pk).update(activated_at=start)
    schedules.run(now=start + timedelta(minutes=10))
    net.refresh_from_db()
    assert net.is_waiting
    schedules.run(now=start + timedelta(minutes=31))
    net.refresh_from_db()
    assert net.status == "cancelled" and "no one took NCS" in net.log.first().text
    assert s.nets.count() == 1


def test_list_only_doesnt_open(office):  # noqa: F811
    make(at_start="list", start_date=date(2026, 12, 8))
    schedules.run(now=datetime(2026, 12, 8, 19, 30, 30, tzinfo=CHI))
    assert not Net.objects.exists()


def test_home_pane_lists_next_ten(client):
    from django.utils import timezone

    today = timezone.localdate()
    make(name="Daily net", recurrence="daily", start_date=today)
    client.force_login(person("v", "KD4VVV"))
    page = client.get("/").content.decode()
    assert "Next scheduled nets" in page and page.count("Daily net") == 10
    assert 'href="/net/">Nets</a>' not in page.split("Next scheduled nets")[0][-400:]
