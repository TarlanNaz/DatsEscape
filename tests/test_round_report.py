import json

import pytest

from tools.round_report import main, summarize


def snapshot(folder, turn, moves=None, alias="entity-0"):
    folder.mkdir(exist_ok=True)
    frame = {"roundId": alias, "turnNo": turn}
    if moves is not None:
        frame["moves"] = moves
    path = folder / f"{alias}-{turn:06d}.json"
    path.write_text(json.dumps(frame), encoding="utf-8")
    return path


def move(action, steps=0, reason=None, alive=True):
    return dict(action=action, completed=not reason, reason=reason, steps=steps, alive=alive)


def test_count_observed_actions_and_separate_recall(tmp_path):
    snapshot(tmp_path, 67, [move("dash", 0), move("dash", 4, "spawn"),
                            move("move", 3, "trap", False), move("turn", 0, "dead", False)])
    snapshot(tmp_path, 68, [move("recall", 0, "recalled", False)] * 2)
    snapshot(tmp_path, 69)
    r = summarize([tmp_path])
    a = r.actions
    assert (a.steps, a.routes, a.cut) == (7, 3, 2)
    assert a.dashes == 2 and a.dash_cuts == {"spawn": 1}
    assert a.deaths == {"trap": 1, "dead": 1} and a.recalled == 2
    assert r.missing == 0 and not r.outcomes


def test_death_before_recall_and_failed_recall(tmp_path):
    snapshot(tmp_path, 15, [move("recall", 0, "dead", False),
                            move("recall", 0, "invalid"), move("wait", 0, "recalled", False)])
    a = summarize([tmp_path]).actions
    assert a.deaths == {"dead": 1}
    assert a.recalled == 1 and not a.routes


def test_restart_counts_gaps_and_uses_results_even_without_prior_snapshot(tmp_path):
    first, second = tmp_path / "start", tmp_path / "resume"
    snapshot(first, 372, [move("dash", 4)])
    snapshot(second, 375, [move("dash", 2, "collision")], alias="entity-9")
    first.with_suffix(".log").write_text("turn=372 accepted dashes=320\n", encoding="utf-8")
    second.with_suffix(".log").write_text(
        "recovered turn=372\nturn=375 wait dashes=320\nturn=375 wait dashes=320\n",
        encoding="utf-8",
    )
    r = summarize([first, second])
    assert r.missing == 2
    assert r.actions.dashes == 2 and r.actions.dash_cuts == {"collision": 1}
    assert r.no_snapshot == [372] and not r.by_strategy
    assert r.outcomes == {"accepted": 1, "wait": 1}


def test_switch_uses_previous_accepted_mode_across_files_and_restarts(tmp_path):
    first, second = tmp_path / "one", tmp_path / "two"
    snapshot(first, 9)
    snapshot(second, 10, [move("dash", 5)])
    snapshot(second, 11, [move("dash", 1, "collision")])
    snapshot(second, 12)
    snapshot(second, 13, [move("dash", 2)])
    first.with_suffix(".log").write_text("turn=9 accepted strategy=patrol\n", encoding="utf-8")
    second.with_suffix(".log").write_text(
        "turn=10 accepted strategy=patrol-push\nturn=11 accepted strategy=patrol-guard\n"
        "turn=12 unknown strategy=patrol\nturn=13 accepted strategy=patrol\n",
        encoding="utf-8",
    )
    r = summarize([second, first])
    assert r.no_snapshot == [13] and r.empty_moves == [11]
    assert r.actions.dashes == 3 and r.actions.finished == 2
    assert r.by_strategy["patrol"].finished == 1
    assert r.by_strategy["patrol-push"].dash_cuts == {"collision": 1}
    assert "patrol-guard" not in r.by_strategy


def test_cli_separates_rounds_and_counts_only_logged_plans(tmp_path, capsys):
    first, second = tmp_path / "one", tmp_path / "two"
    for turn in range(1, 7):
        snapshot(first, turn)
    snapshot(second, 1, [move("dash", 3)])
    first.with_suffix(".log").write_text(
        "turn=1 accepted\nturn=2 wait\nturn=3 late\nturn=4 rejected\n"
        "turn=5 unknown\nturn=6 preview\nturn=7 accepted\n", encoding="utf-8")
    main(["--round", str(first), "--round", str(second)])
    output = capsys.readouterr().out
    assert "Принято на ходах с планом 1/4 (25,0%)" in output
    assert "Принято на ходах с планом –" in output
    assert "Завершено рывков –" in output
    assert "Завершено рывков 1/1 (100,0%)" in output


def test_reject_overlap_and_mixed_rounds(tmp_path):
    first, second = tmp_path / "one", tmp_path / "two"
    snapshot(first, 5)
    snapshot(second, 5)
    with pytest.raises(ValueError, match="повтор хода"):
        summarize([first, second])
    snapshot(first, 6, alias="entity-9")
    with pytest.raises(ValueError, match="несколько раундов"):
        summarize([first])


@pytest.mark.parametrize("bad_move", [
    {"action": "dash", "alive": True, "steps": 2},
    {**move("dash"), "completed": None},
    {**move("move"), "steps": -1},
])
def test_corrupt_results_do_not_count_as_success(tmp_path, bad_move):
    snapshot(tmp_path, 8, [bad_move])
    with pytest.raises(ValueError, match="повреждённый снимок"):
        summarize([tmp_path])


def test_unrelated_json_and_invalid_snapshot(tmp_path, capsys):
    (tmp_path / "other.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="нет снимков"):
        summarize([tmp_path])
    snapshot(tmp_path, 9).write_text('{"private":"not-for-output",', encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        main(["--round", str(tmp_path)])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "повреждённый снимок" in err and "not-for-output" not in err
