"""Paging, search, filters and sorting shared by every list route (#85)."""

import pytest

from listing import (
    MAX_PAGE_SIZE, ListQueryError, ListSpec, like_pattern, list_response, page_ids,
    parse_list_query, positive_id,
)

SPEC = ListSpec(
    key="p.id",
    source="people p",
    search=("p.name", "p.email"),
    sorts={"name": "LOWER(p.name)", "date": "p.created_at"},
    default_sort="date",
    filters={"status": {"hired": "p.status = 'hired'"}, "job_id": (positive_id, "p.job_id = %s")},
)


class Cursor:
    def __init__(self, total, keys=()):
        self.total, self.keys, self.calls = total, keys, []

    def execute(self, query, params):
        self.calls.append((query, params))

    def fetchone(self):
        return (self.total,)

    def fetchall(self):
        return [{"id": key} for key in self.keys]


def test_no_parameters_give_the_first_page_newest_first():
    query = parse_list_query({}, SPEC)

    assert (query.page, query.page_size, query.conditions, query.params) == (1, 25, (), ())
    assert query.order_by == "p.created_at desc NULLS LAST, p.id desc"
    assert parse_list_query({"q": " ", "status": "all", "job_id": "", "page": ""}, SPEC) == query


def test_search_and_filters_become_conditions_with_their_values_as_parameters():
    query = parse_list_query(
        {"q": " 50%_off\\ ", "status": "hired", "job_id": "7", "sort": "name", "order": "ASC"}, SPEC,
    )

    assert query.conditions == (
        "(p.name ILIKE %s OR p.email ILIKE %s)", "p.status = 'hired'", "p.job_id = %s",
    )
    assert query.params == ("%50\\%\\_off\\\\%",) * 2 + (7,)
    assert query.order_by == "LOWER(p.name) asc NULLS LAST, p.id asc"
    assert like_pattern("asha") == "%asha%"


@pytest.mark.parametrize("args, message", [
    ({"page_size": str(MAX_PAGE_SIZE + 1)}, "page_size must be a whole number between 1 and 100"),
    ({"page_size": "0"}, "page_size"),
    ({"page": "-1"}, "page must be"),
    ({"page": "10001"}, "page must be"),
    ({"page": "two"}, "page must be"),
    ({"sort": "name; DROP TABLE people"}, "sort must be one of: name, date"),
    ({"order": "sideways"}, "order must be one of: asc, desc"),
    ({"status": "hired' OR 1=1"}, "status must be one of: hired"),
    ({"job_id": "seven"}, "job_id is not valid"),
    ({"job_id": "99999999999"}, "job_id is not valid"),
    ({"q": "x" * 201}, "q can be at most 200 characters"),
    ({"q": "a\x00b"}, "q contains a character"),
])
def test_anything_else_is_refused(args, message):
    with pytest.raises(ListQueryError, match=message):
        parse_list_query(args, SPEC)


def test_a_page_is_counted_then_read_with_the_callers_scope_first():
    cursor = Cursor(60, keys=[3, 1])
    query = parse_list_query({"page": "2", "job_id": "7"}, SPEC)

    assert page_ids(cursor, SPEC, query, scope=("p.sector_id = %s",), scope_params=(2,)) == ([3, 1], 60)

    (count_sql, count_params), (page_sql, page_params) = cursor.calls
    where = " WHERE p.sector_id = %s AND p.job_id = %s"
    assert (count_sql, count_params) == (f"SELECT COUNT(*) FROM people p{where}", (2, 7))
    assert page_sql == (
        f"SELECT p.id FROM people p{where} "
        "ORDER BY p.created_at desc NULLS LAST, p.id desc LIMIT %s OFFSET %s"
    )
    assert page_params == (2, 7, 25, 25)


def test_a_page_past_the_end_is_empty_without_reading_it():
    cursor = Cursor(25)

    assert page_ids(cursor, SPEC, parse_list_query({"page": "2"}, SPEC)) == ([], 25)
    assert len(cursor.calls) == 1


@pytest.mark.parametrize("page, total, following", [("1", 26, 2), ("2", 26, None), ("1", 25, None), ("1", 0, None)])
def test_the_envelope_names_the_next_page(page, total, following):
    answer = list_response([], total, parse_list_query({"page": page}, SPEC), summary={"hired": 1})

    assert answer == {
        "status": "success", "data": [], "total": total, "page": int(page), "page_size": 25,
        "next_cursor": following, "summary": {"hired": 1},
    }
