"""The declared business day for locally recorded procurement finance events."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

from hive.store import ConflictError

BUSINESS_ZONE = ZoneInfo('Asia/Shanghai')


def validate_as_of(value):
    if value is not None and (not isinstance(value, str) or date.fromisoformat(value).isoformat() != value):
        raise ValueError('截至日须为YYYY-MM-DD。')


def local_day(row):
    value = row.get('recorded_at')
    if not isinstance(value, str):
        raise ConflictError('金融事件缺少明确的记录时间。')
    try:
        recorded = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError as error:
        raise ConflictError('金融事件记录时间格式无效。') from error
    if recorded.tzinfo is None or recorded.utcoffset() is None:
        raise ConflictError('金融事件记录时间缺少时区，不能猜测历史业务日。')
    return recorded.astimezone(BUSINESS_ZONE).date().isoformat()
