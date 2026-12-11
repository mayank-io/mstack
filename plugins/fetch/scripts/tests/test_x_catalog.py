import pytest

from x_catalog import exit_code, parse_args


@pytest.mark.parametrize("result,code", [
    ({"outcome": "end_of_timeline"}, 0),
    ({"outcome": "ok"}, 0),
    ({"outcome": "throttled"}, 5),
    ({"outcome": "aborted", "reason": "challenge"}, 4),
    ({"outcome": "aborted", "reason": "login_wall"}, 3),
    ({"outcome": "aborted", "reason": "not_headed"}, 3),
    ({"outcome": "aborted", "reason": "something_new"}, 4),
    ({"outcome": "aborted", "reason": "navigated_away"}, 6),
])
def test_exit_code(result, code):
    assert exit_code(result) == code


def test_parse_args_defaults_and_strips_at():
    assert parse_args(["@example_acct", "/tmp/x"]) == ("example_acct", "/tmp/x", 5000)


def test_parse_args_rejects_bad_count():
    with pytest.raises(SystemExit) as e:
        parse_args(["example_acct", "/tmp/x", "many"])
    assert e.value.code == 2


def test_parse_args_rejects_non_handle():
    with pytest.raises(SystemExit):
        parse_args(["https://x.com/example_acct", "/tmp/x"])
