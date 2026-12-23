"""CSVStorage and XMLStorage."""

import csv
import logging
import subprocess
import sys
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum

import lxml.etree
import pytest
from pydantic import BaseModel

from omniscrape.crawler import CrawlEngine, Spider
from omniscrape.exceptions import ConfigError
from omniscrape.models import FetchResult
from omniscrape.storage import BaseStorage, CSVStorage, XMLStorage


class Kind(Enum):
    NEW = "new"


class Item(BaseModel):
    name: str
    seen: datetime
    tags: list[str] = []
    extra: dict = {}
    blob: bytes = b""
    missing: None = None


ITEM = Item(name="Café 日本", seen=datetime(2026, 1, 2, 3, 4, tzinfo=UTC), tags=["a", "b"], extra={"k": [1, None]},
            blob=b"\x00\xff")


def read_csv(path):
    csv.field_size_limit(10**7)
    with open(path, encoding="utf-8-sig", newline="") as file:
        return list(csv.reader(file))


def read_xml(path):
    return lxml.etree.parse(str(path)).getroot()


async def save(storage: BaseStorage, *records):
    await storage.write_batch(records)
    await storage.close()


# ------------------------------------------------------------------ CSV
async def test_csv_types(tmp_path):
    path = tmp_path / "a.csv"
    await save(CSVStorage(path), ITEM, {"name": "x", "seen": date(2026, 1, 1), "kind": Kind.NEW, "price": Decimal("1.50")},
               "just text", {"missing": float("nan")})
    assert path.read_bytes().startswith(b"\xef\xbb\xbfname,seen,tags,extra,blob,missing,kind,price,value\r\n")
    rows = read_csv(path)
    assert rows[1] == ["Café 日本", "2026-01-02T03:04:00+00:00", '["a", "b"]', '{"k": [1, null]}', "AP8=", "", "", "", ""]
    assert rows[2] == ["x", "2026-01-01", "", "", "", "", "new", "1.50", ""]
    assert rows[3][-1] == "just text" and rows[4][5] == "nan"
    assert path.read_bytes().count(b"\xef\xbb\xbf") == 1


async def test_csv_late_columns_complete_the_header(tmp_path):
    path = tmp_path / "a.csv"
    storage = CSVStorage(path)
    long = "line\n" * 40_000                                # longer than the csv module reads by default
    await storage.write({"a": long})
    await storage.write({"b": 2, "a": 1})
    assert read_csv(path) == [["a", "b"], [long, ""], ["1", "2"]]     # at once: not only on close
    await storage.write({"c": 3})
    await storage.close()
    assert read_csv(path)[0] == ["a", "b", "c"] and read_csv(path)[-1] == ["", "", "3"]
    assert csv.field_size_limit() == 10**7                  # the limit is put back
    assert list(tmp_path.iterdir()) == [path]


async def test_csv_appends_under_the_existing_header(tmp_path):
    path = tmp_path / "a.csv"
    await save(CSVStorage(path), {"a": 1, "=b": 2})
    storage = CSVStorage(path)
    await save(storage, {"=b": 4, "c": 5, "a": 3})
    assert read_csv(path) == [["a", "'=b", "c"], ["1", "2", ""], ["3", "4", "5"]]
    await save(storage, {"a": 6})                           # reusable after close
    assert read_csv(path)[-1] == ["6", "", ""] and path.read_bytes().count(b"\xef\xbb\xbf") == 1


async def test_csv_a_row_cut_off_by_a_crash_stays_apart(tmp_path):
    path = tmp_path / "a.csv"
    path.write_bytes(b"a,b\r\n1,2\r\n3")
    await save(CSVStorage(path), {"a": 4, "b": 5})
    assert read_csv(path) == [["a", "b"], ["1", "2"], ["3"], ["4", "5"]]


@pytest.mark.parametrize("value", [
    "=1+1", "+cmd|' /C calc'!A0", "-2+3", "@SUM(A1)", "\t=1", "\r=1", "\n=1", "\uff1d1+1", "-1.2.3", "+1 555 123", "-", "+",
    "=cmd", "-1,23", "-1e", "-\u00a01",
])
async def test_csv_formulas_are_defused(tmp_path, value):
    path = tmp_path / "a.csv"
    await save(CSVStorage(path), {value: value})
    header, row = read_csv(path)
    assert header == ["'" + value] and row == ["'" + value]


@pytest.mark.parametrize("value", ["-5", "+5", "-12.50", "-.5", "-1,234.50", "+1.5e-3", "-7%", "1-2", "a=b", " =x", "", -3, -0.5])
async def test_csv_numbers_and_ordinary_text_are_left_alone(tmp_path, value):
    path = tmp_path / "a.csv"
    await save(CSVStorage(path), {"v": value})
    assert read_csv(path)[1] == [str(value)]


async def test_csv_awkward_text(tmp_path):
    path = tmp_path / "a.csv"
    await save(CSVStorage(path), {"a": 'quote " comma , newline \n end', "b": "nul\x00surrogate\udcff", "c": []})
    assert read_csv(path)[1] == ['quote " comma , newline \n end', "nulsurrogate?", "[]"]


async def test_csv_nothing_written_means_no_file(tmp_path):
    await save(CSVStorage(tmp_path / "a.csv"))
    await save(CSVStorage(tmp_path / "b.csv"), {})
    assert not (tmp_path / "a.csv").exists() and (tmp_path / "b.csv").read_bytes() == b""


def killed_while_writing(backend, path, records):
    """Writes ``records`` in another process and kills it: no ``close()``, no ``finally``."""
    code = f"""
import asyncio, sys, time
from omniscrape.storage import {backend.__name__} as Storage

async def main():
    storage = Storage({str(path)!r})
    for record in {records!r}:
        await storage.write(record)
    print("written", flush=True)
    time.sleep(60)

asyncio.run(main())
"""
    process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline().strip() == "written"
    finally:
        process.kill()
        process.communicate()


async def test_csv_killed_after_a_new_column_no_value_moves(tmp_path):
    path = tmp_path / "a.csv"
    killed_while_writing(CSVStorage, path, [{"a": 1}, {"a": 2, "price": "9.99"}])
    assert read_csv(path) == [["a", "price"], ["1", ""], ["2", "9.99"]]
    await save(CSVStorage(path), {"a": 3, "stock": "17"})
    assert read_csv(path) == [["a", "price", "stock"], ["1", "", ""], ["2", "9.99", ""], ["3", "", "17"]]
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("cut", [b'1,"line one\r\nline tw', b'1,"line one\r\n', b'1,"say ""hi', b'1,"'])
async def test_csv_a_row_cut_inside_a_quoted_cell_swallows_nothing(tmp_path, cut):
    path = tmp_path / "a.csv"
    path.write_bytes(b"\xef\xbb\xbfid,text\r\n0,ok\r\n" + cut)
    await save(CSVStorage(path), {"id": 2, "text": "two"})
    await save(CSVStorage(path), {"id": 3, "text": 'quote " inside', "new": 1})
    rows = read_csv(path)
    assert [row[0] for row in rows] == ["id", "0", "1", "2", "3"] and rows[-1] == ["3", 'quote " inside', "1"]


async def test_csv_a_character_cut_in_half_by_a_crash(tmp_path):
    path = tmp_path / "a.csv"
    path.write_bytes("\ufeffname\r\nJos".encode() + "é".encode()[:1])
    for name in ("Ana", "Bo"):                                  # and the file stays readable as UTF-8 afterwards
        await save(CSVStorage(path), {"name": name})
    assert read_csv(path) == [["name"], ["Jos"], ["Ana"], ["Bo"]]


@pytest.mark.parametrize("content,why", [
    ("name,city\r\nJosé,München\r\n".encode("cp1252"), "UTF-8"),
    ("name,city\r\nx,y\r\n".encode("utf-16"), "UTF-8"),
    (b"name;city\r\nJo;Mu\r\n", "commas"),
    (b"name\tcity\r\nJo\tMu\r\n", "commas"),
    (b'"name";"city"\r\n', "commas"),
    (b"a|b|c\n", "commas"),
])
async def test_csv_another_encoding_or_separator_is_left_untouched(tmp_path, content, why):
    path = tmp_path / "a.csv"
    path.write_bytes(content)
    storage = CSVStorage(path)
    with pytest.raises(ConfigError, match=why):
        await storage.write({"name": "Ana", "city": "Köln", "zip": "1"})
    await storage.close()
    assert path.read_bytes() == content and list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("key", ["a;b;c", "a|b", "x\ty"])
async def test_csv_its_own_file_with_such_a_column_name_stays_appendable(tmp_path, key):
    path = tmp_path / "a.csv"
    for n in range(3):
        await save(CSVStorage(path), {key: n})
    await save(CSVStorage(path), {"d;e": 1})
    assert read_csv(path)[0] == [key, "d;e"] and len(read_csv(path)) == 5


# ------------------------------------------------------------------ XML
async def test_xml_a_killed_process_keeps_every_record(tmp_path):
    path = tmp_path / "a.xml"
    killed_while_writing(XMLStorage, path, [{"n": n} for n in range(31)])
    assert path.read_bytes().count(b"</item>") == 31
    await save(XMLStorage(path), {"n": 31})
    assert [i.findtext("n") for i in read_xml(path)] == [str(n) for n in range(32)]


async def test_xml_types(tmp_path):
    path = tmp_path / "a.xml"
    await save(XMLStorage(path), ITEM, {"ok": True, "n": -1.5, "rows": [{"a": 1}]}, "just text")
    first, second, third = read_xml(path)
    assert first.findtext("name") == "Café 日本" and first.findtext("seen") == "2026-01-02T03:04:00+00:00"
    assert [v.text for v in first.find("tags")] == ["a", "b"] and first.findtext("extra/k/value") == "1"
    assert first.findtext("blob") == "AP8=" and first.find("missing").get("null") == "true"
    assert (second.findtext("ok"), second.findtext("n"), second.findtext("rows/value/a")) == ("true", "-1.5", "1")
    assert third.findtext("value") is None and third.findtext("field[@name='value']") == "just text"


async def test_xml_any_key_and_any_text(tmp_path):
    path = tmp_path / "a.xml"
    keys = ["unit price", "1st", "xml", "XmlThing", "item", "value", "field", "a:b", "<x>", 'q"\'&', "", "t\tn\nr\r", "\x01",
            "ключ"]
    text = "a\x00\x0b\x1f<b>&amp;]]>\r\n\ud800\ufffe end </item>\n"
    await save(XMLStorage(path), {key: text for key in keys})
    (item,) = read_xml(path)
    assert [child.tag for child in item] == ["field"] * len(keys)
    assert [child.get("name") for child in item][:12] == keys[:12] and item[12].get("name") == "\ufffd"
    assert item[0].text == "a\ufffd\ufffd\ufffd<b>&amp;]]>\r\n\ufffd\ufffd end </item>\n"


async def test_xml_valid_names_are_elements(tmp_path):
    path = tmp_path / "a.xml"
    await save(XMLStorage(path), {"title": 1, "_a.b-2": 2, "items": 3, "values": 4})
    assert [c.tag for c in read_xml(path)[0]] == ["title", "_a.b-2", "items", "values"]


async def test_xml_appends_and_stays_well_formed(tmp_path):
    path = tmp_path / "a.xml"
    storage = XMLStorage(path)
    await save(storage, {"n": 1})
    await save(storage, {"n": 2})                           # reusable after close
    await save(XMLStorage(path), {"n": 3})
    assert [i.findtext("n") for i in read_xml(path)] == ["1", "2", "3"]


@pytest.mark.parametrize("records", [0, 3, 3000])          # 3000: longer than one block read from the end
async def test_xml_after_a_crash_the_half_record_is_dropped(tmp_path, records, caplog):
    path = tmp_path / "a.xml"
    storage = XMLStorage(path)
    for n in range(records):
        await storage.write({"n": n, "text": "x" * 50})
    await storage.write({"n": "tail"})
    content = path.read_bytes()
    storage._file.close()
    path.write_bytes(content[:-12] + (b"<item><n>" + b"y" * 70_000 if records else b""))
    with pytest.raises(lxml.etree.XMLSyntaxError):
        read_xml(path)
    with caplog.at_level(logging.WARNING):
        await save(XMLStorage(path), {"n": "after"})
    found = [i.findtext("n") for i in read_xml(path)]
    assert found == [str(n) for n in range(records)] + ["after"]


@pytest.mark.parametrize("content", [b"<root/>", b"a,b\n1,2\n", b"<?xml version='1.0'?><items></items>"])
async def test_xml_a_foreign_file_is_not_changed(tmp_path, content):
    path = tmp_path / "a.xml"
    path.write_bytes(content)
    with pytest.raises(ConfigError):
        await XMLStorage(path).write({"n": 1})
    assert path.read_bytes() == content


async def test_xml_nothing_written_means_no_file(tmp_path):
    await save(XMLStorage(tmp_path / "deep" / "a.xml"))
    assert not (tmp_path / "deep" / "a.xml").exists()


@pytest.mark.parametrize("backend,suffix", [(CSVStorage, "csv"), (XMLStorage, "xml")])
async def test_the_engine_writes_and_closes(tmp_path, backend, suffix):
    class Client:
        async def fetch(self, url, **kwargs):
            return FetchResult(url=url, status_code=200, html="<p>x</p>", headers={"content-type": "text/html"})

    class One(Spider):
        start_urls = ["https://a.example/1"]

        async def parse(self, response, selector):
            yield {"url": response.url}
            yield {"url": response.url, "late": 1}

    path = tmp_path / f"items.{suffix}"
    await CrawlEngine(One(), storage=backend(path), client=Client(), obey_robots=False, tier=1).run()
    if suffix == "csv":
        assert read_csv(path) == [["url", "late"], ["https://a.example/1", ""], ["https://a.example/1", "1"]]
    else:
        assert len(read_xml(path)) == 2


async def test_library_writes_nothing_to_stdout(tmp_path, capsys):
    await save(CSVStorage(tmp_path / "a.csv"), {"a": 1})
    await save(XMLStorage(tmp_path / "a.xml"), {"a": 1})
    assert capsys.readouterr().out == ""


def test_the_crawler_does_not_load_the_new_backends():
    code = ("import sys, omniscrape.crawler; "
            "print([m for m in ('omniscrape.storage.csv_backend', 'omniscrape.storage.xml_backend') if m in sys.modules]); "
            "from omniscrape.storage import CSVStorage, XMLStorage; print(CSVStorage.__name__, XMLStorage.__name__)")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=True)
    assert done.stdout.split("\n")[:2] == ["[]", "CSVStorage XMLStorage"]


def named_rows(path):
    header, *rows = read_csv(path)
    return [dict(zip(header, row, strict=False)) for row in rows]


async def append_rows(path, *records):
    storage = CSVStorage(str(path))
    for record in records:
        await storage.write(record)
    await storage.close()


async def test_csv_a_stray_quote_in_an_existing_file_changes_nothing(tmp_path):
    path = tmp_path / "x.csv"
    path.write_bytes(b'\xef\xbb\xbfid,text\r\n1,5" pipe\r\n')
    await append_rows(path, {"id": 2, "text": "b"}, {"id": 3, "text": "c"})
    assert [row["id"] for row in named_rows(path)] == ["1", "2", "3"]


async def test_csv_reopens_its_own_file_whatever_a_column_is_called(tmp_path):
    path = tmp_path / "x.csv"
    await append_rows(path, {"id": 1, "a;b;c": 2})
    await append_rows(path, {"id": 3, "a;b;c": 4})
    assert [row["a;b;c"] for row in named_rows(path)] == ["2", "4"]


async def test_csv_a_last_letter_in_another_encoding_is_not_dropped(tmp_path):
    path = tmp_path / "x.csv"
    before = "name,city\r\nAna,José".encode("cp1252")
    path.write_bytes(before)
    with pytest.raises(ConfigError, match="UTF-8"):
        await append_rows(path, {"name": "b", "city": "c"})
    assert path.read_bytes() == before


@pytest.mark.parametrize("failures, saved", [(2, True), (99, False)])
async def test_csv_a_file_that_another_program_holds(tmp_path, monkeypatch, failures, saved):
    import omniscrape.storage.csv_backend as backend

    real, tries = backend.os.replace, []

    def held(source, target):
        tries.append(1)
        if len(tries) <= failures:
            raise PermissionError("in use")
        real(source, target)

    monkeypatch.setattr(backend.os, "replace", held)
    monkeypatch.setattr(backend.time, "sleep", lambda seconds: None)
    path = tmp_path / "x.csv"
    storage = CSVStorage(str(path))
    await storage.write({"id": 1})
    if saved:
        await storage.write({"id": 2, "new": "n"})
    else:
        with pytest.raises(OSError, match="close the program"):
            await storage.write({"id": 2, "new": "n"})
    await storage.write({"id": 3})
    await storage.close()
    assert [row["id"] for row in named_rows(path)] == (["1", "2", "3"] if saved else ["1", "3"])
    assert [p.name for p in tmp_path.iterdir()] == ["x.csv"]
