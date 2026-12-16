import datetime
import math
from dataclasses import dataclass
from typing import Optional

from loguru import logger

from TiShiNengSdkPrivate import TiShiNengPrivate
from TiShiNengSdkPublic import TiShiNengSdkPublic
from database import get_db
from tsnClient import getTsnClientById

PUBLIC_RECORD_MAX_PAGES = 30
PRIVATE_RECORD_PAGE_SIZE = 50
PRIVATE_RECORD_MAX_PAGES = 50

MILEAGE_KEYS = (
    'allTotalMileage', 'yearsTotalMileage', 'sysTermTotalMileage',
    'totalRange', 'totalMileage', 'sumSportRange', 'sportRange',
)


@dataclass
class RunStats:
    is_public: bool = False
    total_km: Optional[float] = None
    month_km: Optional[float] = None
    week_km: Optional[float] = None
    total_success_count: Optional[int] = None
    today_total_count: int = 0
    today_success_count: int = 0
    today_success_km: float = 0.0

    def __str__(self):
        lines = [f'  版本: {"公版" if self.is_public else "私版"}']
        if self.total_km is not None:
            lines.append(f'  已跑里程(km): {self.total_km:.2f}')
        else:
            lines.append('  已跑里程(km): 未知')
        if self.month_km is not None:
            lines.append(f'  本月里程(km): {self.month_km:.2f}')
        if self.week_km is not None:
            lines.append(f'  本周里程(km): {self.week_km:.2f}')
        if self.total_success_count is not None:
            lines.append(f'  累计成功次数: {self.total_success_count}')
        lines.append(f'  今日提交记录数: {self.today_total_count}')
        lines.append(f'  今日提交成功数: {self.today_success_count}')
        lines.append(f'  今日成功里程(km): {self.today_success_km:.2f}')
        return '\n'.join(lines)


def _parse_float(value) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip().replace(',', '')
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            return None
    else:
        return None
    return number if math.isfinite(number) else None


def _parse_int(value) -> Optional[int]:
    number = _parse_float(value)
    if number is None:
        return None
    return int(number)


def _first_float(data, keys) -> Optional[float]:
    if not isinstance(data, dict):
        return None
    for key in keys:
        number = _parse_float(data.get(key))
        if number is not None:
            return number
    return None


def _first_int(data, keys) -> Optional[int]:
    if not isinstance(data, dict):
        return None
    for key in keys:
        number = _parse_int(data.get(key))
        if number is not None:
            return number
    return None


def as_float(value, default: float = 0.0) -> float:
    number = _parse_float(value)
    return default if number is None else number


def extract_mileage(data) -> Optional[float]:
    """从私版汇总接口的多种结构里提取总里程，找不到时返回 None。"""
    if isinstance(data, dict):
        number = _first_float(data, MILEAGE_KEYS)
        if number is not None:
            return number
        for key, value in data.items():
            lowered = str(key).lower()
            if 'mileage' in lowered or 'range' in lowered:
                number = _parse_float(value)
                if number is not None:
                    return number
        for value in data.values():
            if isinstance(value, (dict, list)):
                number = extract_mileage(value)
                if number is not None:
                    return number
        return None
    if isinstance(data, list):
        for item in data:
            number = extract_mileage(item)
            if number is not None:
                return number
        return None
    return _parse_float(data)


def to_date(value) -> Optional[datetime.date]:
    """把秒/毫秒时间戳或日期字符串转换成本地日期。"""
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    if value is None or isinstance(value, bool):
        return None
    try:
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            try:
                timestamp = float(text)
            except ValueError:
                try:
                    return datetime.datetime.fromisoformat(text).date()
                except ValueError:
                    return None
        else:
            timestamp = float(value)
        if not math.isfinite(timestamp):
            return None
        if timestamp > 1e11:
            timestamp /= 1000
        return datetime.datetime.fromtimestamp(timestamp).date()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def is_success(record, is_public: bool) -> bool:
    if not isinstance(record, dict):
        return False
    key = 'status' if is_public else 'sportStatus'
    return str(record.get(key, '')) == '1'


def record_km(record, is_public: bool) -> float:
    if not isinstance(record, dict):
        return 0.0
    for key in ('sportRange', 'formatSportRange', 'runSportRange', 'reachRange'):
        if key in record and str(record[key]) not in ('', '-', 'None'):
            return as_float(record[key])
    return 0.0


def record_time(record) -> Optional[datetime.date]:
    if not isinstance(record, dict):
        return None
    for key in ('startTime', 'start_time', 'startDate'):
        if key in record and record[key] not in (None, ''):
            date_value = to_date(record[key])
            if date_value is not None:
                return date_value
    return None


def _unique_records(records):
    unique = []
    seen_ids = set()
    for row in records:
        if not isinstance(row, dict):
            continue
        raw_id = row.get('id')
        if raw_id is not None and raw_id != '':
            key = str(raw_id)
            if key in seen_ids:
                continue
            seen_ids.add(key)
        unique.append(row)
    return unique


async def fetch_public_records(tsn: TiShiNengSdkPublic, period: str, max_pages: int = PUBLIC_RECORD_MAX_PAGES):
    """按日期分组翻页拉取公版记录，遇到空页或重复记录时停止。"""
    records = []
    seen_ids = set()
    for page in range(1, max_pages + 1):
        resp = await tsn.listExerciseRecord(1, period, page) or {}
        rows = resp.get('records') or []
        if not rows:
            break
        duplicated = False
        for row in rows:
            if not isinstance(row, dict):
                continue
            raw_id = row.get('id')
            if raw_id is not None and raw_id != '':
                key = str(raw_id)
                if key in seen_ids:
                    duplicated = True
                    break
                seen_ids.add(key)
            records.append(row)
        if duplicated:
            break
    return records


async def fetch_private_records(tsn: TiShiNengPrivate, page_size: int = PRIVATE_RECORD_PAGE_SIZE,
                                max_pages: int = PRIVATE_RECORD_MAX_PAGES):
    """翻页拉取私版记录，遇到空页或重复记录时停止。"""
    records = []
    seen_ids = set()
    for page in range(1, max_pages + 1):
        resp = await tsn.appSportRecordList(2, page, page_size) or {}
        rows = resp.get('data') or []
        if not rows:
            break
        duplicated = False
        for row in rows:
            if not isinstance(row, dict):
                continue
            raw_id = row.get('id')
            if raw_id is not None and raw_id != '':
                key = str(raw_id)
                if key in seen_ids:
                    duplicated = True
                    break
                seen_ids.add(key)
            records.append(row)
        if duplicated:
            break
    return records


async def _public_periods_for_today(tsn: TiShiNengSdkPublic, today: datetime.date):
    """接口的日期分组可能是天或月，优先选择与今天匹配的分组。"""
    month = today.strftime('%Y-%m')
    day = today.isoformat()
    periods = []
    try:
        base = await tsn.listExerciseRecord(1, '', 1) or {}
    except Exception as e:
        logger.warning(f'公版获取日期分组失败，按当月查询: {e}')
        base = {}
    for item in base.get('dates') or []:
        value = item.get('date') if isinstance(item, dict) else item
        if not value:
            continue
        text = str(value)
        if text in (day, month) and text not in periods:
            periods.append(text)
    if not periods:
        periods.append(month)
    return periods


def _summary_success_count(summary) -> Optional[int]:
    if not isinstance(summary, dict):
        return None
    total = 0
    found = False
    for run_type in ('morningRun', 'sunRun', 'freedomRun'):
        run_data = summary.get(run_type)
        if isinstance(run_data, dict):
            succeed = _parse_int(run_data.get('succeed'))
            if succeed is not None:
                total += succeed
                found = True
    return total if found else None


def _summary_mileage(summary) -> Optional[float]:
    if not isinstance(summary, dict):
        return None
    total = 0.0
    found = False
    for run_type in ('morningRun', 'sunRun', 'freedomRun'):
        run_data = summary.get(run_type)
        if isinstance(run_data, dict):
            distance = _parse_float(run_data.get('runSportRange'))
            if distance is not None:
                total += distance
                found = True
    return total if found else None


def _fill_today(result: RunStats, records, is_public: bool, today: datetime.date):
    today_rows = [row for row in records if record_time(row) == today]
    success_rows = [row for row in today_rows if is_success(row, is_public)]
    result.today_total_count = len(today_rows)
    result.today_success_count = len(success_rows)
    result.today_success_km = sum(record_km(row, is_public) for row in success_rows)


async def crawl_run_stats_public(tsn: TiShiNengSdkPublic, today: Optional[datetime.date] = None) -> RunStats:
    today = today or datetime.date.today()
    result = RunStats(is_public=True)
    stats = {}
    summary = {}
    try:
        stats = await tsn.statisticsExerciseRecord() or {}
    except Exception as e:
        logger.warning(f'公版 statisticsExerciseRecord 失败: {e}')
    try:
        summary = await tsn.sumExerciseRecord() or {}
    except Exception as e:
        logger.warning(f'公版 sumExerciseRecord 失败: {e}')
    if not isinstance(stats, dict):
        stats = {}
    if not isinstance(summary, dict):
        summary = {}

    result.total_km = _first_float(stats, ('allTotalMileage', 'yearsTotalMileage', 'sysTermTotalMileage'))
    if result.total_km is None:
        result.total_km = _summary_mileage(summary)
    result.month_km = _first_float(stats, ('monthTotalMileage',))
    result.week_km = _first_float(stats, ('weekTotalMileage',))
    result.total_success_count = _first_int(stats, ('allNum', 'yearsNum', 'totalCountZongSunRun'))
    if result.total_success_count is None:
        result.total_success_count = _summary_success_count(summary)

    records = []
    for period in await _public_periods_for_today(tsn, today):
        records.extend(await fetch_public_records(tsn, period))
    _fill_today(result, _unique_records(records), True, today)
    return result


async def crawl_run_stats_private(tsn: TiShiNengPrivate, today: Optional[datetime.date] = None) -> RunStats:
    today = today or datetime.date.today()
    result = RunStats(is_public=False)
    summary = {}
    try:
        summary = await tsn.sumSportRecord() or {}
    except Exception as e:
        logger.warning(f'私版 sumSportRecord 失败: {e}')
    result.total_km = extract_mileage(summary)
    result.total_success_count = _first_int(summary, ('totalCount', 'sumCount'))

    records = await fetch_private_records(tsn)
    _fill_today(result, records, False, today)
    return result


async def crawl_run_stats_for_account(account_id: int) -> RunStats:
    async for db in get_db():
        tsn = await getTsnClientById(account_id, db)
        if tsn.isPublic():
            return await crawl_run_stats_public(tsn)
        return await crawl_run_stats_private(tsn)
