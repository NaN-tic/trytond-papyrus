import logging
import os
import tempfile
from pathlib import Path


logger = logging.getLogger(__name__)


class FileDataManager:
    """Own source files until commit, and recover claims after a crash.

    A crash after database commit but before cleanup can import a file again:
    filesystem cleanup and database commit cannot be atomic together.
    """
    def __init__(self):
        self.queue = []

    def put(self, path):
        self.queue.append(path)

    def claim(self, path, queue_id):
        directory = Path(tempfile.mkdtemp(
                prefix=f'.papyrus-{queue_id}-', dir=path.parent))
        claimed = directory / path.name
        try:
            path.rename(claimed)
        except BaseException:
            directory.rmdir()
            raise
        self.put(claimed)
        return claimed

    def recover(self, directory, queue_id):
        for claim_dir in sorted(directory.glob(f'.papyrus-{queue_id}-*')):
            if not claim_dir.is_dir() or claim_dir.is_symlink():
                continue
            paths = list(claim_dir.iterdir())
            if not paths:
                claim_dir.rmdir()
            for path in sorted(paths):
                if path not in self.queue and (path.is_file() or path.is_symlink()):
                    self.put(path)
                    yield path

    def __eq__(self, other):
        if not isinstance(other, FileDataManager):
            return NotImplemented
        return True

    def abort(self, trans):
        self._restore()

    def tpc_begin(self, trans):
        pass

    def commit(self, trans):
        pass

    def tpc_vote(self, trans):
        pass

    def tpc_finish(self, trans):
        for path in self.queue:
            try:
                path.unlink(missing_ok=True)
                path.parent.rmdir()
            except OSError:
                logger.exception('Could not remove imported Papyrus source %s', path)

        self._finish()

    def tpc_abort(self, trans):
        self._restore()

    def _restore(self):
        for path in self.queue:
            try:
                # link never overwrites a newer source with the same name.
                os.link(path, path.parent.parent / path.name,
                    follow_symlinks=False)
                path.unlink()
                path.parent.rmdir()
            except FileExistsError:
                # Keep the older claim for the next processing attempt.
                pass
            except OSError:
                logger.exception('Could not restore Papyrus source %s', path)
        self._finish()

    def _finish(self):
        self.queue = []
