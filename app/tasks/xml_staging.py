"""Disk-backed qualified XML values, independent of the final column layout."""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
import json
from typing import Iterator

from ..disk_table import quote_identifier
from ..xml_sources import XmlSource


class XmlStage:
    def __init__(self, connection, table: str) -> None:
        self.connection = connection
        self.table = table
        self.accepted = 0
        self.rejected = 0
        self.pending = 0

    def append(self, source: XmlSource, fields=None, *, reason: str = '') -> None:
        """Store each document before the next source is opened.

        JSON contains ordered qualified paths with integer occurrence indices;
        it never infers numbers or changes the original string values.
        """
        accepted = fields is not None
        payload = json.dumps(list(fields.items()), ensure_ascii=False,
                             separators=(',', ':')) if accepted else ''
        self.connection.execute(
            f'INSERT INTO {quote_identifier(self.table)} '
            '(accepted, path, archive, member, member_reference, payload, reason) '
            'VALUES (?, ?, ?, ?, ?, ?, ?)',
            (int(accepted), source.path, source.archive, source.member,
             source.member_reference, payload, reason),
        )
        # Insert immediately, with one visible first row and bounded WAL
        # transactions thereafter. The SQLite cache spills to disk; Python
        # never retains a batch of full XML documents.
        self.pending += 1
        if self.accepted + self.rejected == 0 or self.pending >= 128:
            self.flush()
        if accepted:
            self.accepted += 1
        else:
            self.rejected += 1

    def flush(self) -> None:
        self.connection.commit()
        self.pending = 0

    def rows(self, *, accepted: bool) -> Iterator[tuple[XmlSource, object]]:
        position = 0
        while True:
            cursor = self.connection.execute(
                f'SELECT rowid, path, archive, member, member_reference, payload, reason '
                f'FROM {quote_identifier(self.table)} WHERE accepted = ? AND rowid > ? '
                'ORDER BY rowid LIMIT 1', (int(accepted), position),
            )
            try:
                row = cursor.fetchone()
            finally:
                cursor.close()
            if row is None:
                return
            position, path, archive, member, reference, payload, reason = row
            source = XmlSource(path, archive, member, reference)
            # Close the statement before yielding: result batches can write
            # through another connection without holding an old read snapshot.
            if accepted:
                fields = OrderedDict(
                    (tuple((name, index) for name, index in key), value)
                    for key, value in json.loads(payload)
                )
                yield source, fields
            else:
                yield source, reason


@contextmanager
def staged_xml_rows(store):
    """Remove the private spool on success, cancellation and every failure."""
    table = store.new_name('xml_qualified_stage')
    try:
        with store.connect() as connection:
            connection.execute('PRAGMA synchronous=NORMAL')
            connection.execute(
                f'CREATE TABLE {quote_identifier(table)} '
                '(accepted INTEGER NOT NULL, path TEXT NOT NULL, archive TEXT NOT NULL, '
                'member TEXT NOT NULL, member_reference TEXT NOT NULL, '
                'payload TEXT NOT NULL, reason TEXT NOT NULL)'
            )
            connection.commit()
            yield XmlStage(connection, table)
    finally:
        store.drop(table)
