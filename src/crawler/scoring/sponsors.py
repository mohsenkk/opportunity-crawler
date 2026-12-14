import csv
import json
import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

from crawler.models.opportunity import SponsorMatch

_FILES = {"GB": ("uk_sponsors.csv", "uk_sponsors.json"), "NL": ("nl_sponsors.csv", "nl_sponsors.json")}
_NAME_COLUMNS = ("organization name", "organisation name", "company name", "name", "naam", "naam organisatie")
_SUFFIX = {"limited", "ltd", "plc", "llp", "bv", "nv", "inc", "corporation", "corp"}


def normalize(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold().replace("&", " and ")
    value = re.sub(r"\b([bn])\.v\.?(?=\W|$)", r"\1v", value)
    words = re.findall(r"[^\W_]+", value)
    while len(words) > 1 and words[-1] in _SUFFIX:
        words.pop()
    return " ".join(words)


@dataclass(frozen=True)
class SponsorHit:
    status: SponsorMatch = "not_checked"
    name: str | None = None


class SponsorRegisters:
    def __init__(self, directory: Path) -> None:
        self.organizations: dict[str, dict[str, set[str]]] = {}
        for country, names in _FILES.items():
            for name in names:
                path = directory / name
                if path.is_file():
                    for label in self.read(path):
                        key = normalize(label)
                        if key:
                            self.organizations.setdefault(country, {}).setdefault(key, set()).add(label)

    @staticmethod
    def read(path: Path) -> list[str]:
        if path.suffix == ".json":
            with path.open(encoding="utf-8-sig") as file:
                rows = json.load(file)
        else:
            with path.open(encoding="utf-8-sig", newline="") as file:
                sample = file.read(4096)
                file.seek(0)
                try:
                    dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
                except csv.Error:
                    dialect = csv.excel
                rows = list(csv.DictReader(file, dialect=dialect))
        if not isinstance(rows, list):
            raise ValueError(f"{path.name}: expected a list of sponsor organizations")
        names = []
        for row in rows:
            if isinstance(row, str) and row.strip():
                names.append(row.strip())
            elif isinstance(row, dict):
                keymap = {str(key).strip().lower(): value for key, value in row.items()}
                name = next((keymap.get(key) for key in _NAME_COLUMNS
                             if isinstance(keymap.get(key), str) and keymap[key].strip()), None)
                if name:
                    names.append(name.strip())
        if rows and not names:
            raise ValueError(f"{path.name}: no recognized sponsor organization names")
        return names

    def lookup(self, country: str, employer: str | None) -> SponsorHit:
        entries = self.organizations.get(country)
        if not entries or not employer:
            return SponsorHit()
        target = normalize(employer)
        if not target:
            return SponsorHit()
        if target in entries:
            names = sorted(entries[target], key=lambda label: (label.casefold(), label))
            exact = next((name for name in names if name.casefold() == employer.strip().casefold()), None)
            if exact or len(names) == 1:
                return SponsorHit("licensed_match", exact or names[0])
            return SponsorHit("possible_match", names[0])
        if len(target) >= 8:
            best: tuple[float, str] = (0, "")
            for name in entries:
                if abs(len(name) - len(target)) > max(len(name), len(target)) * 0.18:
                    continue
                similarity = SequenceMatcher(None, target, name, autojunk=False).ratio()
                best = max(best, (similarity, name))
            if best[0] >= 0.90:
                return SponsorHit("possible_match", sorted(entries[best[1]])[0])
        return SponsorHit("no_match")
