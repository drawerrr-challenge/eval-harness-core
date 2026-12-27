from pathlib import Path

from drawerrr_eval.case_loader import case_set_name


def test_case_set_name_uses_folder_not_dot(tmp_path: Path):
    cases_dir = tmp_path / "data_leakage"
    cases_dir.mkdir()
    case_file = cases_dir / "cases.jsonl"
    case_file.write_text("x\n", encoding="utf-8")
    assert case_set_name(cases_dir, case_file) == "data_leakage"