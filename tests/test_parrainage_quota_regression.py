import json
from datetime import date, datetime, timezone

from lib.bump_autres_schedule import generate_slots, _day_bounds
from lib.parrainage_bump_proof import parse_remaining
from tools.notify_slack import build_payload as notifications_payload
from tools.slack_daily_status import build_dashboard_data, build_payload


def test_five_slots_after_observed_quota_reset_on_every_paris_day():
    import random
    # Historical account readings on 19-24 December: old quota at 00:07-02:07 UTC,
    # fresh 5/5 from 04:52 UTC. Use 06:00 UTC as a conservative window, not a
    # claim of an exact reset time. Keep DST and five slots in the Paris day.
    for day in (date(2026,12,25), date(2027,3,28), date(2027,10,31)):
        start,end = _day_bounds(day)
        for seed in range(20):
            plans=generate_slots(day, now=start, rng=random.Random(seed))
            assert len(plans)==5 and all(s['status']=='planned' for s in plans)
            assert all(datetime.fromisoformat(s['planned_at']) >= datetime.combine(day,datetime.min.time(),timezone.utc).replace(hour=6) for s in plans)
            assert all(datetime.fromisoformat(s['planned_at']) < end for s in plans)


def test_global_quota_is_not_confused_with_individual_offer_or_flash():
    assert parse_remaining("3/5 restantes aujourd'hui\nBoosts\nRemonter toutes mes annonces\n2/5 restante(s) aujourd'hui\nRemettre en haut (3/5)")==2
    assert parse_remaining("Remonter toutes mes annonces\n4 / 5 boosts restants aujourd\u2019hui\nRemettre en haut (1/5)")==4
    assert parse_remaining("Remonter toutes mes annonces\n2/5 restantes aujourd'hui\nRemonter toutes mes annonces\n3/5 restantes aujourd'hui") is None
    assert parse_remaining("Remonter toutes mes annonces\nRemettre en haut (2/5)") is None


def test_uncertain_parrainage_boost_is_audited_not_individual_slack_noise():
    raw={"level":"WARNING","platform":"parrainage-co","event":"post_verify_failure","action":"scheduled_bump","result":"BUMP_UNCONFIRMED","block_reason":"bump_result_unknown"}
    assert notifications_payload([raw],"C_TEST") is None
    assert notifications_payload([{**raw,"platform":"code-parrainage"}],"C_TEST") is not None
    assert notifications_payload([{**raw,"level":"ERROR","event":"workflow_error","result":"BUMP_NOT_STARTED","block_reason":"bump_not_started"}],"C_TEST") is not None


def test_daily_summary_uses_paris_day_and_does_not_invent_failed_boosts():
    now=datetime(2026,12,24,23,30,tzinfo=timezone.utc)
    plan={"period_date":"2026-12-25","slots":[{"index":0,"status":"planned","planned_at":"2026-12-25T07:00:00+00:00"}]}
    summary=build_dashboard_data(now=now,schedule=plan,ledger={},candidates=[],super_info={'eligible':False,'last_at':now.isoformat()},monitor_info={'health':'healthy'})
    assert summary['current_period'] and not summary['schedule_missing']
    plan['slots'][0].update(status='dispatched',planned_at='2026-12-25T07:00:00+00:00')
    later=datetime(2026,12,25,8,0,tzinfo=timezone.utc)
    summary=build_dashboard_data(now=later,schedule=plan,ledger={'site_completions':{'2026-12-25:0':['code']}},candidates=[],super_info={'paused':True,'eligible':True},monitor_info={'health':'healthy'})
    text=json.dumps(build_payload(summary,'C_TEST'),ensure_ascii=False)
    assert 'non confirm' in text and 'en retard' not in text
    assert summary['super']['health'] == 'paused'
    assert 'en pause' not in text
    assert 'Super-Parrain' not in build_payload(summary,'C_TEST')['text']