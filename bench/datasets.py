"""Public benchmark datasets: where each comes from, its checksum, its licence and its credit.

    python -I bench/datasets.py list               # licences, credits, CI flag, status
    python -I bench/datasets.py fetch febrl         # download into the data directory, checked
    python -I bench/datasets.py fetch all

Downloads are untrusted data. Each dataset goes in its own directory under the data directory
(``$CONCILIUM_DATA``, default ``~/.cache/concilium-data``; an older ``~/.cache/med-mdm-data`` is
read where it is), outside the repository, and is never committed. Every file has a pinned
SHA-256; a download that does not match is deleted. Scripts that read the files live in
``bench/`` and run with ``python -I``.

``ci`` says whether the licence lets CI download and run the dataset. Where no licence is
stated, the dataset is "unclear, local benchmark only, not for CI or redistribution", and its
scores are labelled "local only" in reports.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

UNCLEAR = "unclear, local benchmark only, not for CI or redistribution"
USER_AGENT = "concilium-benchmark/0.1.0 (research benchmark script)"


@dataclass(frozen=True)
class File:
    name: str
    url: str
    sha256: str | None  # None: never downloaded, so nothing is pinned yet


@dataclass(frozen=True)
class Dataset:
    name: str
    title: str
    kind: str  # "matching" or "fusion"
    page: str  # where the data and its terms are described
    licence: str
    licence_source: str  # where the licence statement was read
    credit: str
    ci: bool
    files: tuple[File, ...]
    status: str = "available"
    notes: tuple[str, ...] = field(default_factory=tuple)

    @property
    def local_only(self) -> bool:
        return not self.ci


_RL = "https://raw.githubusercontent.com/J535D165/recordlinkage/master/recordlinkage/datasets/febrl"
_SPLINK = "https://raw.githubusercontent.com/moj-analytical-services/splink_datasets/master/data"
_LUNA = "https://www.lunadong.com/datasets"
_LEIPZIG = "https://dbs.uni-leipzig.de/files/datasets"

DATASETS: dict[str, Dataset] = {
    d.name: d
    for d in (
        Dataset(
            name="febrl",
            title="Febrl synthetic person records, data sets 1 to 4",
            kind="matching",
            page="https://github.com/J535D165/recordlinkage/tree/master/recordlinkage/datasets/febrl",
            licence=(
                "ANU Open Source License (derived from the Mozilla Public License 1.1). The Febrl "
                "manual says: 'The Febrl program code and associated documentation and data files "
                "are published under the ANU Open Source License'; it permits free use, "
                "modification and redistribution of the data files. The copies used here are the "
                "ones bundled in the recordlinkage package (BSD-3-Clause, Jonathan de Bruin)."
            ),
            licence_source=(
                "https://users.cecs.anu.edu.au/~Peter.Christen/Febrl/febrl-0.2.2/febrldoc-0.2.2/"
                "node4.html; the 0.3 manual lists the same licence as Appendix H"
            ),
            credit=(
                "Febrl (Freely Extensible Biomedical Record Linkage), Peter Christen and Tim "
                "Churches, Australian National University; data files as packaged by the "
                "recordlinkage Python package, Jonathan de Bruin."
            ),
            ci=True,
            files=(
                File(
                    "dataset1.csv",
                    f"{_RL}/dataset1.csv",
                    "637acf9db993a77cc49d479c7c53b739a748615f272a050ff973e8038b1b9cb6",
                ),
                File(
                    "dataset2.csv",
                    f"{_RL}/dataset2.csv",
                    "0c86efe0910769fbb13fb8c6fa01a7eedcd9a53a8ab8965b2946f87dcd7c4195",
                ),
                File(
                    "dataset3.csv",
                    f"{_RL}/dataset3.csv",
                    "0e667330458ae88dd3d6b9cab39af4e7629a2fef98a810d0ea5f15e48220bdbf",
                ),
                File(
                    "dataset4a.csv",
                    f"{_RL}/dataset4a.csv",
                    "07c7cb3f0a8d88180e80317f2a60499dee4e8324a44c38059f4e7fed0a8b4488",
                ),
                File(
                    "dataset4b.csv",
                    f"{_RL}/dataset4b.csv",
                    "2eed76c99fa2237be3ec013a123427926d4158abcb3a8f65874d6c7f1358cf2c",
                ),
            ),
            notes=("Synthetic: generated with Febrl's data set generator; no real people.",),
        ),
        Dataset(
            name="fake_1000",
            title="Splink built-in sample fake_1000 (1,000 made-up person records, labelled)",
            kind="matching",
            page="https://github.com/moj-analytical-services/splink_datasets",
            licence="MIT License, Copyright (c) 2023 MoJ Analytical Services (repository LICENSE).",
            licence_source=(
                "https://raw.githubusercontent.com/moj-analytical-services/splink_datasets/"
                "master/LICENSE"
            ),
            credit="Splink datasets, Ministry of Justice Analytical Services (MIT).",
            ci=True,
            files=(
                File(
                    "fake_1000.csv",
                    f"{_SPLINK}/fake_1000.csv",
                    "66f9b8f92b9b082ef982fe18c77030fbed8780f06ce1d40d7106be5a72392e2a",
                ),
            ),
            notes=("Synthetic, with a 'cluster' column giving the true person.",),
        ),
        Dataset(
            name="book",
            title="Data fusion: Book (AbeBooks author lists, 2007)",
            kind="fusion",
            page="https://www.lunadong.com/fusionDataSets.htm",
            licence=f"No licence or terms of use stated on the page: {UNCLEAR}.",
            licence_source="https://www.lunadong.com/fusionDataSets.htm (read 2026-12-29)",
            credit=(
                "Collected from AbeBooks.com in 2007. Described in X. Yin, J. Han and P. S. Yu, "
                "'Truth discovery with multiple conflicting information providers on the web', "
                "IEEE TKDE 20:796-808, 2008; and X. L. Dong, L. Berti-Equille and D. Srivastava, "
                "'Integrating conflicting data: the role of source dependence', VLDB 2009. "
                "Data page: Xin Luna Dong."
            ),
            ci=False,
            files=(
                File(
                    "book.zip",
                    f"{_LUNA}/book.zip",
                    "2967800b3bf99eebd25807b8f28dea77c64d93a574806fe82d76e548642c6e65",
                ),
                File(
                    "book_golden.txt",
                    f"{_LUNA}/book_golden.txt",
                    "7b05f0b1b96bb0d264b4e4ce2ce9175225fb877e02a93e984233b20643b84fcd",
                ),
                File(
                    "book_silver.txt",
                    f"{_LUNA}/book_silver.txt",
                    "256077c22da128ef72cf63076a407f8ad56615295ef7cf50aec4ea41d1376fe6",
                ),
            ),
            notes=("Bibliographic data: bookstores' author lists for computer-science books.",),
        ),
        Dataset(
            name="abt_buy",
            title="Leipzig benchmark: Abt-Buy (product offers, perfect mapping)",
            kind="matching",
            page="https://dbs.uni-leipzig.de/research/projects/benchmark-datasets-for-entity-resolution",
            licence=f"Not read: the page did not answer. Treated as {UNCLEAR}.",
            licence_source="page unreachable 2026-12-29",
            credit=(
                "H. Koepcke, A. Thor and E. Rahm, 'Evaluation of entity resolution approaches on "
                "real-world match problems', PVLDB 3(1), 2010; Database Group, Leipzig University."
            ),
            ci=False,
            files=(File("Abt-Buy.zip", f"{_LEIPZIG}/Abt-Buy.zip", None),),
            status=(
                "not downloaded: dbs.uni-leipzig.de timed out (no connection after 30-120 s) "
                "on 2026-12-29; no mirror used"
            ),
        ),
        Dataset(
            name="dblp_acm",
            title="Leipzig benchmark: DBLP-ACM (bibliographic records, perfect mapping)",
            kind="matching",
            page="https://dbs.uni-leipzig.de/research/projects/benchmark-datasets-for-entity-resolution",
            licence=f"Not read: the page did not answer. Treated as {UNCLEAR}.",
            licence_source="page unreachable 2026-12-29",
            credit=(
                "H. Koepcke, A. Thor and E. Rahm, PVLDB 3(1), 2010; Database Group, Leipzig "
                "University."
            ),
            ci=False,
            files=(File("DBLP-ACM.zip", f"{_LEIPZIG}/DBLP-ACM.zip", None),),
            status="not downloaded: same site, unreachable on 2026-12-29",
        ),
    )
}


def data_root() -> Path:
    """``$CONCILIUM_DATA``, else ``~/.cache/concilium-data``. Data fetched before the rename to
    Concilium, in ``~/.cache/med-mdm-data`` (or ``$MEDMDM_DATA``), is read where it is, so
    nothing is downloaded again."""
    env = os.environ.get("CONCILIUM_DATA") or os.environ.get("MEDMDM_DATA")
    if env:
        return Path(env)
    root, old = Path.home() / ".cache" / "concilium-data", Path.home() / ".cache" / "med-mdm-data"
    return old if not root.exists() and old.is_dir() else root


def raw_dir(name: str) -> Path:
    return data_root() / name / "raw"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class ChecksumError(RuntimeError):
    pass


def verify(ds: Dataset, folder: Path | None = None) -> dict[str, Path]:
    """Paths of a dataset's files, each checked against its pinned checksum."""
    folder = folder or raw_dir(ds.name)
    out = {}
    for f in ds.files:
        p = folder / f.name
        if not p.is_file():
            raise FileNotFoundError(
                f"{p} is missing; run: python -I bench/datasets.py fetch {ds.name}"
            )
        if f.sha256 is None:
            raise ChecksumError(f"{ds.name}/{f.name} has no pinned checksum")
        got = sha256(p)
        if got != f.sha256:
            raise ChecksumError(f"{p}: sha256 {got} does not match the pinned {f.sha256}")
        out[f.name] = p
    return out


def fetch(ds: Dataset, *, timeout: float = 60.0) -> dict[str, Path]:
    """Download a dataset's files into its own directory and check every checksum."""
    if any(f.sha256 is None for f in ds.files):
        raise ChecksumError(f"{ds.name}: {ds.status}")
    folder = raw_dir(ds.name)
    folder.mkdir(parents=True, exist_ok=True)
    for f in ds.files:
        p = folder / f.name
        if p.is_file() and sha256(p) == f.sha256:
            continue
        req = urllib.request.Request(f.url, headers={"User-Agent": USER_AGENT})
        tmp = p.with_suffix(p.suffix + ".part")
        with urllib.request.urlopen(req, timeout=timeout) as r, open(tmp, "wb") as out:
            while chunk := r.read(1 << 20):
                out.write(chunk)
        got = sha256(tmp)
        if got != f.sha256:
            tmp.unlink()
            raise ChecksumError(f"{f.url}: sha256 {got} does not match the pinned {f.sha256}")
        tmp.replace(p)
    return verify(ds, folder)


def licence_table() -> str:
    rows = [
        "| Dataset | Licence | Clear for CI | Credit | Status |",
        "|---|---|---|---|---|",
    ]
    for d in DATASETS.values():
        ci = "yes" if d.ci else "no (local only)"
        rows.append(f"| {d.title} | {d.licence} | {ci} | {d.credit} | {d.status} |")
    return "\n".join(rows)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="licences, credits, CI flag and status")
    f = sub.add_parser("fetch", help="download and check one dataset, or all")
    f.add_argument("name", choices=[*DATASETS, "all"])
    args = p.parse_args(argv)
    if args.cmd == "list":
        print(licence_table())
        return 0
    names = list(DATASETS) if args.name == "all" else [args.name]
    failed = 0
    for n in names:
        try:
            paths = fetch(DATASETS[n])
            print(f"{n}: ok ({len(paths)} files in {raw_dir(n)})")
        except Exception as e:  # report and go on with the next dataset
            failed += 1
            print(f"{n}: FAILED: {e}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
