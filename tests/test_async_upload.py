"""Tests for asynchronous web UI upload handling (issue #222).

Processing already ran in BackgroundTasks; the gap was the synchronous
file copy inside the async upload handler, which blocked the event loop
(and therefore status/websocket requests) for large files.
"""

import asyncio
import io
import os
import threading

from digital_asset_harvester.web import api


class FakeUpload:
    def __init__(self, filename, content):
        self.filename = filename
        self.file = io.BytesIO(content)


class FakeBackgroundTasks:
    def __init__(self):
        self.tasks = []

    def add_task(self, func, *args):
        self.tasks.append((func, args))


def test_save_upload_runs_off_event_loop_thread(tmp_path, monkeypatch):
    copy_threads = []
    real_copy = api.shutil.copyfileobj

    def recording_copy(src, dst):
        copy_threads.append(threading.get_ident())
        return real_copy(src, dst)

    monkeypatch.setattr(api.shutil, "copyfileobj", recording_copy)
    dest = str(tmp_path / "upload.mbox")
    main_thread = threading.get_ident()
    asyncio.run(api._save_upload(FakeUpload("a.mbox", b"From x\n\nbody"), dest))
    assert open(dest, "rb").read() == b"From x\n\nbody"
    assert copy_threads and copy_threads[0] != main_thread


def test_upload_mbox_schedules_background_processing():
    background = FakeBackgroundTasks()
    response = asyncio.run(
        api.upload_files(background, files=[FakeUpload("mail.mbox", b"From x\n\nbody")], logger_factory=None)
    )
    assert response.status_code == 303
    assert len(background.tasks) == 1
    func, args = background.tasks[0]
    assert func is api.process_mbox_file
    temp_path = args[1]
    try:
        assert open(temp_path, "rb").read() == b"From x\n\nbody"
    finally:
        os.remove(temp_path)


def test_upload_eml_files_schedules_background_processing():
    background = FakeBackgroundTasks()
    files = [FakeUpload("a.eml", b"Subject: a"), FakeUpload("../b.eml", b"Subject: b")]
    response = asyncio.run(api.upload_files(background, files=files, logger_factory=None))
    assert response.status_code == 303
    func, args = background.tasks[0]
    assert func is api.process_eml_files
    temp_dir = args[1]
    try:
        assert sorted(os.listdir(temp_dir)) == ["a.eml", "b.eml"]
    finally:
        for name in os.listdir(temp_dir):
            os.remove(os.path.join(temp_dir, name))
        os.rmdir(temp_dir)
