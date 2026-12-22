"""Paging, search, filters and sorting for every list the dashboards show (#85).

A list route describes itself with a ``ListSpec`` and answers one envelope:

    {"status": "success", "data": [...], "total": 134,
     "page": 2, "page_size": 25, "next_cursor": 3}

``next_cursor`` is the ``page`` to ask for next, or null on the last one. Query
parameters: ``page``, ``page_size`` (at most 100), ``q``, ``sort``, ``order``
and the list's own filters, where ``all`` or nothing means no filter. Anything
else is refused with a ListQueryError, which routes answer with a 400.
"""

from dataclasses import dataclass, field
from public_errors import InputError

DEFAULT_PAGE_SIZE = 25
MAX_PAGE_SIZE = 100
# Deep pages make PostgreSQL walk everything before them; search is the way there.
MAX_PAGE = 10_000
MAX_SEARCH_CHARS = 200


class ListQueryError(InputError):
    """A query parameter the list cannot apply; the message is safe to show."""


@dataclass(frozen=True)
class ListSpec:
    """What one list can be searched, filtered and sorted by.

    Every value here is SQL written in the code. A request only ever chooses
    among the keys, and its own values travel as parameters.
    """

    key: str  # the unique column that identifies a row and breaks sorting ties
    source: str  # FROM ..., with the joins that search, filters and sorting need
    sorts: dict  # name -> column
    default_sort: str
    default_order: str = 'desc'
    search: tuple = ()  # the columns q looks in
    # name -> {value: condition}, or (parse, condition with one %s)
    filters: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ListQuery:
    page: int
    page_size: int
    conditions: tuple
    params: tuple
    order_by: str


def _whole_number(args, name, default, largest):
    raw = (args.get(name) or '').strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if not 1 <= value <= largest:
        raise ListQueryError(f'{name} must be a whole number between 1 and {largest}')
    return value


def positive_id(raw):
    """A filter's parse function for ids."""
    value = int(raw)
    if not 1 <= value <= 2_147_483_647:
        raise ValueError
    return value


def like_pattern(text):
    """An ILIKE pattern that finds the text itself, whatever characters it holds."""
    escaped = text.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
    return f'%{escaped}%'


def _choice(value, name, choices):
    if value not in choices:
        raise ListQueryError(f"{name} must be one of: {', '.join(choices)}")
    return value


def parse_list_query(args, spec):
    """The page, conditions and order that a request's query string asks for."""
    conditions, params = [], []

    text = (args.get('q') or '').strip()
    if len(text) > MAX_SEARCH_CHARS:
        raise ListQueryError(f'q can be at most {MAX_SEARCH_CHARS} characters')
    if '\x00' in text:
        raise ListQueryError('q contains a character that cannot be searched')
    if text and spec.search:
        conditions.append('(' + ' OR '.join(f'{column} ILIKE %s' for column in spec.search) + ')')
        params.extend([like_pattern(text)] * len(spec.search))

    for name, rule in spec.filters.items():
        value = (args.get(name) or '').strip()
        if value in ('', 'all'):
            continue
        if isinstance(rule, dict):
            conditions.append(rule[_choice(value, name, rule)])
            continue
        parse, condition = rule
        try:
            params.append(parse(value))
        except ValueError:
            raise ListQueryError(f'{name} is not valid') from None
        conditions.append(condition)

    sort = _choice((args.get('sort') or spec.default_sort).strip(), 'sort', spec.sorts)
    order = _choice((args.get('order') or spec.default_order).strip().lower(), 'order', ('asc', 'desc'))
    return ListQuery(
        page=_whole_number(args, 'page', 1, MAX_PAGE),
        page_size=_whole_number(args, 'page_size', DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE),
        conditions=tuple(conditions),
        params=tuple(params),
        order_by=f'{spec.sorts[sort]} {order} NULLS LAST, {spec.key} {order}',
    )


def _first(row):
    """The only value of a row from either a plain or a dict cursor."""
    return next(iter(row.values())) if isinstance(row, dict) else row[0]


def page_ids(cursor, spec, query, *, scope=(), scope_params=(), source_params=()):
    """(the keys of one page's rows in order, how many rows there are in all).

    ``scope`` holds conditions the route always applies, such as the caller's
    sector. Loading the other columns by key afterwards keeps expensive joins
    to the rows that are shown.
    """
    conditions = [*scope, *query.conditions]
    where = f" WHERE {' AND '.join(conditions)}" if conditions else ''
    params = (*source_params, *scope_params, *query.params)
    cursor.execute(f'SELECT COUNT(*) FROM {spec.source}{where}', params)
    total = _first(cursor.fetchone())
    offset = (query.page - 1) * query.page_size
    if offset >= total:
        return [], total
    cursor.execute(
        f'SELECT {spec.key} FROM {spec.source}{where} ORDER BY {query.order_by} LIMIT %s OFFSET %s',
        (*params, query.page_size, offset),
    )
    return [_first(row) for row in cursor.fetchall()], total


def list_response(rows, total, query, **extra):
    """The envelope every list answers with."""
    return {
        'status': 'success',
        'data': rows,
        'total': total,
        'page': query.page,
        'page_size': query.page_size,
        'next_cursor': query.page + 1 if query.page * query.page_size < total else None,
        **extra,
    }
