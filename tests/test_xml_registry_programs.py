from pathlib import Path

from exporters.xml_exporter import build_xml
from utils.constants import VALID_PROGRAMS
from utils.xml_safe import safe_fromstring_xml


def test_xml_uses_exact_active_mintrud_program_titles():
    # GetLearnProgram?IsActive=true, response supplied with the December 2026 report.
    snapshot = Path(__file__).with_name("data") / "mintrud_active_programs.tsv"
    expected = dict(line.split("\t", 1) for line in snapshot.read_text(encoding="utf-8").splitlines())
    xml = build_xml([{"program": code} for code in VALID_PROGRAMS])
    root = safe_fromstring_xml(xml)
    actual = {test.get("learnProgramId"): test.findtext("LearnProgramTitle")
              for test in root.findall("./RegistryRecord/Test")}
    assert actual == expected
