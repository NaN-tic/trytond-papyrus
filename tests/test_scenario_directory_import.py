import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from proteus import Model
from trytond.modules.papyrus.datamanager import FileDataManager
from trytond.pool import Pool
from trytond.tests.test_tryton import drop_db
from trytond.tests.tools import activate_modules
from trytond.transaction import Transaction


class TestDirectoryImport(unittest.TestCase):

    def setUp(self):
        drop_db()
        super().setUp()

    def tearDown(self):
        drop_db()
        super().tearDown()

    def test(self):
        config = activate_modules('papyrus')
        Sequence = Model.get('ir.sequence')
        SequenceType = Model.get('ir.sequence.type')
        page_type, = SequenceType.find([('name', '=', 'Papyrus Page')])
        document_type, = SequenceType.find([('name', '=', 'Papyrus Document')])
        page_sequence = Sequence(name='Page Sequence', sequence_type=page_type)
        page_sequence.save()
        document_sequence = Sequence(
            name='Document Sequence', sequence_type=document_type)
        document_sequence.save()

        with tempfile.TemporaryDirectory() as source:
            Queue = Model.get('papyrus.queue')
            queue = Queue(name='Directory', type='page',
                page_sequence=page_sequence, document_sequence=document_sequence,
                source_directory=source)
            queue.save()
            ServerQueue = Pool(config.database_name).get('papyrus.queue')
            source_path = Path(source) / 'scan.pdf'
            locks = {ServerQueue._table: [queue.id]}

            # The producer replaces the file after it was read, before commit.
            source_path.write_bytes(b'first')
            with Transaction().start(config.database_name, config.user,
                    _lock_records=locks):
                ServerQueue.process([ServerQueue(queue.id)])
                source_path.write_bytes(b'second')
            self.assertEqual(source_path.read_bytes(), b'second')
            Page = Model.get('papyrus.page')
            pages = Page.find([])
            self.assertEqual([(p.filename, p.data) for p in pages],
                [('scan.pdf', b'first')])

            # A rollback must retain both the claim and its replacement.
            with self.assertRaisesRegex(RuntimeError, 'rollback'):
                with Transaction().start(config.database_name, config.user,
                        _lock_records=locks):
                    ServerQueue.process([ServerQueue(queue.id)])
                    source_path.write_bytes(b'third')
                    raise RuntimeError('rollback')
            self.assertEqual(source_path.read_bytes(), b'third')
            self.assertEqual(len(Page.find([])), 1)

            # Retrying imports the older claim and the newer source exactly once.
            with Transaction().start(config.database_name, config.user,
                    _lock_records=locks):
                ServerQueue.process([ServerQueue(queue.id)])
            pages = Page.find([])
            self.assertCountEqual([(p.filename, p.data) for p in pages], [
                    ('scan.pdf', b'first'), ('scan.pdf', b'second'),
                    ('scan.pdf', b'third')])
            self.assertEqual(list(Path(source).iterdir()), [])

            # A claim left by a process crash is recovered by the next run.
            source_path.write_bytes(b'crash')
            FileDataManager().claim(source_path, queue.id)
            with Transaction().start(config.database_name, config.user,
                    _lock_records=locks):
                ServerQueue.process([ServerQueue(queue.id)])
            pages = Page.find([])
            self.assertCountEqual([p.data for p in pages],
                [b'first', b'second', b'third', b'crash'])
            self.assertEqual(list(Path(source).iterdir()), [])

            # A rollback without a replacement restores the visible source.
            source_path.write_bytes(b'restored')
            with self.assertRaisesRegex(RuntimeError, 'rollback'):
                with Transaction().start(config.database_name, config.user,
                        _lock_records=locks):
                    ServerQueue.process([ServerQueue(queue.id)])
                    raise RuntimeError('rollback')
            self.assertEqual(source_path.read_bytes(), b'restored')
            self.assertEqual(list(Path(source).iterdir()), [source_path])

            # A young source remains untouched until its delay is removed.
            queue.delay = timedelta(days=1)
            queue.save()
            queue.click('process')
            self.assertEqual(source_path.read_bytes(), b'restored')
            queue.delay = None
            queue.save()
            queue.click('process')
            self.assertCountEqual([p.data for p in Page.find([])],
                [b'first', b'second', b'third', b'crash', b'restored'])
            self.assertEqual(list(Path(source).iterdir()), [])