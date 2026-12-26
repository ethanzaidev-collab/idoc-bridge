"""Feeds both parsers with damaged IDocs. Whatever comes in, the answer is an order or a readable list of problems.

python -m evals.fuzz                      # 200,000 cases on all cores
python -m evals.fuzz --cases 2000000
"""

from __future__ import annotations

import argparse
import os
import random
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor

from evals.world import START, items
from idoc_bridge import documents
from idoc_bridge.idoc import IdocError, flat, read, xml
from idoc_bridge.idoc.model import MAX_PROBLEMS
from mocks.erp import Erp

PIECES = [
    b"<", b">", b"</", b"/>", b"&", b"&amp;", b"&#0;", b"&#x41;", b"]]>", b"<![CDATA[", b"<!--", b"-->", b"<?pi ?>",
    b"<!DOCTYPE x [<!ENTITY a 'b'>]>", b'<E1EDL24 SEGMENT="1">', b"</E1EDL24>", b'<IDOC BEGIN="1">', b"</IDOC>",
    b"<DELVRY03>", b"<POSNR>", b"</POSNR>", b"EDI_DC40  ", b"EDI_DS40  ", b"E2EDL24007", b"E2EDL20004", b"E2EDL24001",
    b"E2EDL19", b"\r\n", b"\n", b"\r", b"\x00", b"\xff\xfe", b"\xef\xbb\xbf", b"\xc3", b"\xe2\x80\xa8", b" " * 70, b"0",
    b"-", b",", b"1e9", b"NaN", "٣".encode(), b"0000000000000000", b"\x1f", "\U0001f69a".encode(),
]  # fmt: skip
SLOW = 1.0  # seconds that one small file may take


def bases() -> list[bytes]:
    erp = Erp("t", START)
    some = items(("104711", "5", "PCE"), ("ROPE-9", "2.5", "KGM"))
    for format in ("xml", "flat"):
        erp.create("80001", some, format=format)
        erp.change("80001", {"000010": ("7", "7")}, format)
        erp.delete("80001", format)
    files = [bytes(one["payload"]) for one in erp.outgoing]
    return [*files, files[3] + files[4]]


def damage(data: bytes, chance: random.Random) -> bytes:
    """One to eight random injuries."""
    for _ in range(chance.randint(1, 8)):
        at = chance.randrange(len(data) + 1)
        upto = min(len(data), at + chance.choice((1, 2, 5, 30, 300)))
        match chance.randrange(8):
            case 0:
                data = data[:at] + bytes([chance.randrange(256)]) + data[at + 1 :]
            case 1:
                data = data[:at] + data[upto:]
            case 2:
                data = data[:at] + data[at:upto] + data[at:]
            case 3 | 4:
                data = data[:at] + chance.choice(PIECES) + data[at:]
            case 5:
                data = data[:at]
            case 6:
                parts = data.split(b"\n")
                chance.shuffle(parts)
                data = b"\n".join(parts)
            case 7:
                piece = chance.choice(PIECES)
                data = data[:at] + piece + data[at + len(piece) :]
    return data


def one(data: bytes) -> str:
    """What came of it: refused, understood, or a description of what must not happen."""
    began = time.perf_counter()
    try:
        idocs = read(data)
        orders = [documents.shipping_order(idoc, "IDOCBRIDGE") for idoc in idocs]
    except IdocError as error:
        if not 1 <= len(error.problems) <= MAX_PROBLEMS:
            return f"{len(error.problems)} problems"
        if any(not (p.where and p.reason) or not str(p).isprintable() or len(str(p)) > 1000 for p in error.problems):
            return "a message that nobody can read"
        result = "refused"
    except Exception as error:
        return f"{type(error).__name__}: {str(error)[:60]}"
    else:
        for idoc, order in zip(idocs, orders, strict=True):
            if order.function != "DEL" and not order.items:
                return "an order without items"
            for module in (xml, flat):
                (again,) = module.read(module.write([idoc]))
                if documents.shipping_order(again, "IDOCBRIDGE") != order:
                    return f"another order after writing it as {module.__name__}"
        result = "understood"
    return result if time.perf_counter() - began < SLOW else "too slow"


def batch(job: tuple[int, int]) -> tuple[Counter[str], dict[str, bytes]]:
    seed, cases = job
    chance, files = random.Random(seed), bases()
    found: Counter[str] = Counter()
    samples: dict[str, bytes] = {}
    for _ in range(cases):
        data = damage(chance.choice(files), chance)
        result = one(data)
        found[result] += 1
        if result not in ("refused", "understood"):
            samples.setdefault(result, data)
    return found, samples


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--cases", type=int, default=200_000)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    began, size = time.monotonic(), 5_000
    jobs = [(args.seed * 1_000_000 + number, size) for number in range(max(1, args.cases // size))]
    total: Counter[str] = Counter()
    samples: dict[str, bytes] = {}
    with ProcessPoolExecutor(os.cpu_count()) as pool:
        for found, some in pool.map(batch, jobs):
            total += found
            samples = some | samples
    good = total["refused"] + total["understood"]
    print(
        f"{sum(total.values()):,} damaged files: {total['refused']:,} refused with a reason, "
        f"{total['understood']:,} still understood, {sum(total.values()) - good:,} neither. "
        f"{time.monotonic() - began:.0f} s."
    )
    for result, data in samples.items():
        print(f"{total[result]:>8,}  {result}\n          {data[:300]!r}")
    return 1 if samples else 0


if __name__ == "__main__":
    sys.exit(main())
