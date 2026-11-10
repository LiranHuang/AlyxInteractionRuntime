from pathlib import Path
from tempfile import TemporaryDirectory
from alyx_interaction_runtime.app.process_locks import try_file_lock, unlock_file

with TemporaryDirectory() as root:
    path = Path(root) / 'lock'
    first = try_file_lock(path)
    assert first is not None
    assert try_file_lock(path) is None
    unlock_file(first)
    second = try_file_lock(path)
    assert second is not None
    unlock_file(second)
print('native process lock ok')
