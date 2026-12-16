import datetime
import unittest
from unittest.mock import AsyncMock, patch

import runStatsServer
from runStatsServer import (
    as_float,
    crawl_run_stats_for_account,
    extract_mileage,
    fetch_private_records,
    fetch_public_records,
    is_success,
    record_km,
    to_date,
)

TODAY = datetime.date.today()
YESTERDAY = TODAY - datetime.timedelta(days=1)
MONTH = TODAY.strftime('%Y-%m')


def ts_ms(day, hour, minute=0):
    return int(datetime.datetime.combine(day, datetime.time(hour, minute)).timestamp() * 1000)


def ts_sec(day, hour, minute=0):
    return int(datetime.datetime.combine(day, datetime.time(hour, minute)).timestamp())


class FakePublicClient:
    def __init__(self, stats=None, summary=None, dates=None, pages=None):
        self.stats = stats
        self.summary = summary
        self.dates = dates or []
        self.pages = pages or {}
        self.calls = []

    def isPublic(self):
        return True

    async def statisticsExerciseRecord(self):
        if isinstance(self.stats, Exception):
            raise self.stats
        return self.stats

    async def sumExerciseRecord(self):
        if isinstance(self.summary, Exception):
            raise self.summary
        return self.summary

    async def listExerciseRecord(self, runStatus=1, date='', datePageIndex=1):
        self.calls.append((runStatus, date, datePageIndex))
        if date == '':
            return {'dates': self.dates, 'records': []}
        rows = (self.pages.get(date) or {}).get(datePageIndex, [])
        return {'records': rows}


class FakePrivateClient:
    def __init__(self, summary=None, pages=None):
        self.summary = summary
        self.pages = pages or {}
        self.calls = []

    def isPublic(self):
        return False

    async def sumSportRecord(self):
        if isinstance(self.summary, Exception):
            raise self.summary
        return self.summary

    async def appSportRecordList(self, sportType=2, pageIndex=1, pageSize=10):
        self.calls.append((sportType, pageIndex, pageSize))
        return {'data': self.pages.get(pageIndex, [])}


class TestHelpers(unittest.TestCase):
    def test_as_float_handles_commas_and_invalid_values(self):
        self.assertEqual(as_float('1,234.5'), 1234.5)
        self.assertEqual(as_float('-'), 0.0)
        self.assertEqual(as_float(None, default=-1.0), -1.0)
        self.assertEqual(as_float('NaN'), 0.0)

    def test_to_date_accepts_seconds_milliseconds_and_iso(self):
        self.assertEqual(to_date(ts_ms(TODAY, 8)), TODAY)
        self.assertEqual(to_date(ts_sec(TODAY, 8)), TODAY)
        self.assertEqual(to_date(TODAY.isoformat()), TODAY)
        self.assertIsNone(to_date(''))
        self.assertIsNone(to_date('not-a-date'))

    def test_record_status_and_distance(self):
        self.assertTrue(is_success({'status': 1}, True))
        self.assertTrue(is_success({'status': '1'}, True))
        self.assertFalse(is_success({'status': '0'}, True))
        self.assertFalse(is_success({'status': '1', 'sportStatus': '0'}, False))
        self.assertTrue(is_success({'sportStatus': 1}, False))
        self.assertEqual(record_km({'sportRange': '', 'formatSportRange': '-', 'runSportRange': '1.50'}, True), 1.5)
        self.assertEqual(record_km({'sportRange': '0'}, True), 0.0)
        self.assertEqual(record_km({}, True), 0.0)

    def test_extract_mileage_variants(self):
        self.assertEqual(extract_mileage({'totalRange': {'bad': 1}, 'totalMileage': '7.5'}), 7.5)
        self.assertEqual(extract_mileage({'nested': {'items': [{'runSportRange': '2,345.50'}]}}), 2345.5)
        self.assertEqual(extract_mileage('3.5'), 3.5)
        self.assertIsNone(extract_mileage({'foo': 'bar'}))
        self.assertIsNone(extract_mileage({}))


class TestRunStatsServer(unittest.IsolatedAsyncioTestCase):
    async def test_public_stats_and_today_records(self):
        older_rows = [
            {'id': f'old-{i}', 'status': '1', 'sportRange': '1.00', 'startTime': ts_ms(YESTERDAY, 8, i)}
            for i in range(9)
        ]
        page1 = older_rows + [
            {'id': 't1', 'status': '1', 'sportRange': '2.50', 'startTime': ts_ms(TODAY, 7)},
        ]
        page2 = [
            {'id': 't2', 'status': 1, 'formatSportRange': '1.00', 'startTime': ts_ms(TODAY, 8)},
            {'id': 't3', 'status': '0', 'sportRange': '3.00', 'startTime': ts_ms(TODAY, 9)},
            {'id': 't4', 'status': '1', 'sportRange': '', 'formatSportRange': '-', 'runSportRange': '1.50',
             'startTime': ts_sec(TODAY, 10)},
            {'id': 'y1', 'status': '1', 'sportRange': '4.00', 'startTime': ts_ms(YESTERDAY, 18)},
        ]
        client = FakePublicClient(
            stats={
                'allTotalMileage': '12.50',
                'yearsTotalMileage': '8.00',
                'monthTotalMileage': '3.20',
                'weekTotalMileage': '1.10',
                'allNum': 15,
            },
            summary={'sunRun': {'succeed': 99, 'runSportRange': '99'}},
            dates=[{'date': MONTH}],
            pages={MONTH: {1: page1, 2: page2}},
        )

        result = await runStatsServer.crawl_run_stats_public(client, TODAY)

        self.assertTrue(result.is_public)
        self.assertEqual(result.total_km, 12.5)
        self.assertEqual(result.month_km, 3.2)
        self.assertEqual(result.week_km, 1.1)
        self.assertEqual(result.total_success_count, 15)
        self.assertEqual(result.today_total_count, 4)
        self.assertEqual(result.today_success_count, 3)
        self.assertAlmostEqual(result.today_success_km, 5.0)
        self.assertEqual([call[2] for call in client.calls if call[1] == MONTH], [1, 2, 3])
        text = str(result)
        self.assertIn('版本: 公版', text)
        self.assertIn('已跑里程(km): 12.50', text)
        self.assertIn('本月里程(km): 3.20', text)
        self.assertIn('累计成功次数: 15', text)
        self.assertIn('今日提交记录数: 4', text)
        self.assertIn('今日提交成功数: 3', text)
        self.assertIn('今日成功里程(km): 5.00', text)

    async def test_public_falls_back_to_summary_and_day_grouping(self):
        day = TODAY.isoformat()
        client = FakePublicClient(
            stats=RuntimeError('statistics unavailable'),
            summary={
                'morningRun': {'runSportRange': '2.00', 'succeed': '3'},
                'sunRun': {'runSportRange': '3.50', 'succeed': 2},
                'freedomRun': {'runSportRange': '0', 'succeed': '0'},
            },
            dates=[{'date': day}],
            pages={day: {1: [
                {'id': 'd1', 'status': '1', 'sportRange': '1.20', 'startTime': ts_ms(TODAY, 6, 30)},
            ]}},
        )

        result = await runStatsServer.crawl_run_stats_public(client, TODAY)

        self.assertEqual(result.total_km, 5.5)
        self.assertIsNone(result.month_km)
        self.assertIsNone(result.week_km)
        self.assertEqual(result.total_success_count, 5)
        self.assertEqual(result.today_total_count, 1)
        self.assertEqual(result.today_success_count, 1)
        self.assertAlmostEqual(result.today_success_km, 1.2)
        self.assertEqual([call[2] for call in client.calls if call[1] == day], [1, 2])
        text = str(result)
        self.assertIn('已跑里程(km): 5.50', text)
        self.assertNotIn('本月里程', text)
        self.assertNotIn('本周里程', text)

    async def test_public_unknown_mileage_is_not_reported_as_zero(self):
        client = FakePublicClient(stats={}, summary={}, dates=[{'date': MONTH}], pages={})
        result = await runStatsServer.crawl_run_stats_public(client, TODAY)
        self.assertIsNone(result.total_km)
        self.assertIsNone(result.total_success_count)
        self.assertEqual(result.today_total_count, 0)
        text = str(result)
        self.assertIn('已跑里程(km): 未知', text)
        self.assertNotIn('累计成功次数', text)

    async def test_fetch_public_records_stops_on_duplicate_page(self):
        client = FakePublicClient(pages={MONTH: {
            1: [{'id': 1}, {'id': 2}],
            2: [{'id': 2}, {'id': 3}],
            3: [{'id': 4}],
        }})
        records = await fetch_public_records(client, MONTH)
        self.assertEqual([row['id'] for row in records], [1, 2])
        self.assertEqual([call[2] for call in client.calls], [1, 2])

    async def test_private_stats_and_today_records(self):
        client = FakePrivateClient(
            summary={'totalRange': '18.60', 'totalCount': '9'},
            pages={
                1: [
                    {'id': 'p1', 'sportStatus': 1, 'sportRange': '3.20', 'startTime': ts_ms(TODAY, 7, 10)},
                    {'id': 'p2', 'sportStatus': '0', 'sportRange': '4.00', 'startTime': ts_ms(TODAY, 8, 10)},
                    {'id': 'p3', 'status': '1', 'sportStatus': '0', 'sportRange': '6.00',
                     'startTime': ts_ms(TODAY, 8, 20)},
                ],
                2: [
                    {'id': 'p4', 'sportStatus': '1', 'formatSportRange': '2.00', 'startTime': ts_sec(TODAY, 9, 10)},
                    {'id': 'p5', 'sportStatus': 1, 'sportRange': '5.00', 'startTime': ts_ms(YESTERDAY, 9, 10)},
                ],
            },
        )

        result = await runStatsServer.crawl_run_stats_private(client, TODAY)

        self.assertFalse(result.is_public)
        self.assertEqual(result.total_km, 18.6)
        self.assertIsNone(result.month_km)
        self.assertIsNone(result.week_km)
        self.assertEqual(result.total_success_count, 9)
        self.assertEqual(result.today_total_count, 4)
        self.assertEqual(result.today_success_count, 2)
        self.assertAlmostEqual(result.today_success_km, 5.2)
        self.assertEqual(client.calls, [(2, 1, 50), (2, 2, 50), (2, 3, 50)])
        text = str(result)
        self.assertIn('版本: 私版', text)
        self.assertIn('已跑里程(km): 18.60', text)
        self.assertIn('今日提交记录数: 4', text)
        self.assertIn('今日提交成功数: 2', text)
        self.assertIn('今日成功里程(km): 5.20', text)

    async def test_private_stats_survive_summary_failure(self):
        client = FakePrivateClient(
            summary=RuntimeError('summary unavailable'),
            pages={1: [{'id': 'p1', 'sportStatus': 1, 'sportRange': '2.00', 'startTime': ts_ms(TODAY, 7)}]},
        )
        result = await runStatsServer.crawl_run_stats_private(client, TODAY)
        self.assertIsNone(result.total_km)
        self.assertIsNone(result.total_success_count)
        self.assertEqual(result.today_success_count, 1)
        self.assertAlmostEqual(result.today_success_km, 2.0)
        self.assertIn('已跑里程(km): 未知', str(result))

    async def test_fetch_private_records_dedupes_and_stops(self):
        client = FakePrivateClient(pages={
            1: [{'id': 1}, {'id': 2}],
            2: [{'id': 2}, {'id': 3}],
            3: [{'id': 4}],
        })
        records = await fetch_private_records(client)
        self.assertEqual([row['id'] for row in records], [1, 2])
        self.assertEqual([call[1] for call in client.calls], [1, 2])

    async def test_account_dispatch(self):
        public_client = FakePublicClient(stats={}, summary={}, dates=[{'date': MONTH}], pages={})
        private_client = FakePrivateClient(summary={'totalRange': '1.00'}, pages={})

        async def fake_get_db():
            yield object()

        with patch.object(runStatsServer, 'get_db', fake_get_db), \
                patch.object(runStatsServer, 'getTsnClientById', new=AsyncMock(return_value=public_client)):
            public_result = await crawl_run_stats_for_account(1)
        with patch.object(runStatsServer, 'get_db', fake_get_db), \
                patch.object(runStatsServer, 'getTsnClientById', new=AsyncMock(return_value=private_client)):
            private_result = await crawl_run_stats_for_account(2)

        self.assertTrue(public_result.is_public)
        self.assertFalse(private_result.is_public)
        self.assertEqual(private_result.total_km, 1.0)


if __name__ == '__main__':
    unittest.main()
