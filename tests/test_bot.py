import asyncio
import os
import time
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi import HTTPException, Request

with patch.dict(os.environ, API_ID="1", API_HASH="test", BOT_TOKEN="1:test",
                ADMIN_ENABLED="false", STORAGE_BACKEND="local", MAX_FILE_MB="1",
                MAX_CONCURRENT_TRANSFERS="3", ALLOWED_USER_IDS="",
                REDIS_URL="redis://localhost", DATABASE_URL="postgresql://localhost"):
    from app import state
    from app.client_ip import client_ip
    from api import routes
    from bot.handlers import upload
    from config import session_key, env_int
    from db.database import Database, check_storage
    import docker_start


def request(ip="10.0.0.3", real="203.0.113.1"):
    return Request(dict(type="http", client=(ip, 5000), method="GET",
                        asgi={"spec_version": "2.4"}, headers=[
                            (b"x-railway-edge", b"edge"), (b"x-real-ip", real.encode()),
                            (b"range", b"bytes=1-2")]))


class ConfigurationTests(unittest.TestCase):
    def test_session_secret(self):
        with self.assertLogs(level="WARNING"):
            keys = [session_key(value) for value in (None, "short", "short",
                                                     "change-this-to-a-long-random-string")]
        self.assertEqual(len(set(keys)), 4)
        self.assertTrue(all(len(k) >= 32 for k in keys))
        self.assertEqual(session_key("a" * 32), "a" * 32)

    def test_proxy_limits(self):
        with patch.dict(os.environ, RAILWAY_ENVIRONMENT_ID="test"):
            self.assertNotEqual(client_ip(request()), client_ip(request(real="203.0.113.2")))
            self.assertEqual(client_ip(request(real="invalid")), "10.0.0.3")
            self.assertEqual(client_ip(request(ip="8.8.8.8")), "8.8.8.8")
        with patch.dict(os.environ, RAILWAY_ENVIRONMENT_ID=""):
            self.assertEqual(client_ip(request()), "10.0.0.3")

    def test_volume_before_drop_privileges(self):
        with patch.object(docker_start, "os") as system:
            system.geteuid.return_value = 0
            system.fstat.return_value.st_mode = 0o500
            docker_start.main()
            system.fchown.assert_called_once_with(system.open.return_value, 10001, 10001)
            system.fchmod.assert_called_once_with(system.open.return_value, 0o700)
            calls = [c[0] for c in system.mock_calls]
            self.assertLess(calls.index("setgid"), calls.index("setuid"))
            self.assertLess(calls.index("setuid"), calls.index("execv"))


class TransferTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.db = self.enterContext(patch.object(Database, "pool", AsyncMock()))
        self.db.execute.return_value = "INSERT 0 1"
        self.enterContext(patch.object(state, "UPLOAD_DIR", self.root))
        self.enterContext(patch.object(upload, "UPLOAD_DIR", self.root))
        self.enterContext(patch.object(upload, "get_mode", AsyncMock(return_value={"ttl": 0})))
        self.enterContext(patch.object(routes, "limited", AsyncMock(return_value=False)))

    def message(self, data):
        return SimpleNamespace(document=SimpleNamespace(file_name="same.txt", file_size=len(data)),
                               photo=None, from_user=SimpleNamespace(id=1), reply=AsyncMock(),
                               data=data, id=42)

    async def stream_media(self, message):
        await asyncio.sleep(0)
        yield message.data

    async def test_parallel_uploads(self):
        data = [bytes([i]) for i in range(12)]
        await asyncio.gather(*(upload.process_upload(self.message(b), AsyncMock(), self) for b in data))
        rows = [c.args for c in self.db.execute.await_args_list if "INSERT INTO pending" in c.args[0]]
        self.assertEqual(len(set(row[1] for row in rows)), 12)
        self.assertCountEqual([Path(row[2]).read_bytes() for row in rows], data)
        self.assertEqual(len(list(self.root.iterdir())), 12)

    async def test_unknown_size(self):
        message = self.message(b"unknown")
        message.document.file_size = None
        await upload.process_upload(message, AsyncMock(), self)
        self.db.execute.assert_not_awaited()
        self.assertFalse(list(self.root.iterdir()))

    async def test_old_temps_only(self):
        for name in (".filelink-old", ".filelink-active", "unrelated"):
            folder = self.root / name
            folder.mkdir()
            temp = folder / "payload.temp"
            temp.write_bytes(b"test")
            old = time.time() - 90000
            if name != ".filelink-active":
                os.utime(temp, (old, old))
            os.utime(folder, (old, old))
        state.clean_temp_files()
        self.assertCountEqual([p.name for p in self.root.iterdir()], [".filelink-active", "unrelated"])

    async def test_storage_failure_keeps_row(self):
        self.db.fetchrow.return_value = None
        self.db.fetch.return_value = [{"file_id": "id", "path": "key"}]
        with patch.object(state, "remove_object", side_effect=OSError), self.assertLogs("app.state"):
            await state.cleanup_once()
        self.db.execute.assert_not_awaited()

    async def test_bucket_range_and_disable(self):
        self.db.fetchrow.side_effect = [dict(path="key", name="test.txt"), None]
        with patch.object(routes, "STORAGE_BACKEND", "s3"), patch.object(routes, "s3", Mock()) as s3, \
                patch.object(routes, "redis_client", AsyncMock()):
            body = Mock()
            body.iter_chunks.return_value = iter([b"bc"])
            s3.get_object.return_value = dict(Body=body, ContentLength=2, ContentRange="bytes 1-2/3")
            response = await routes.get_file("id", request())
            self.assertEqual(response.status_code, 206)
            self.assertEqual(s3.get_object.call_args.kwargs["Range"], "bytes=1-2")
            self.assertEqual(response.headers["content-range"], "bytes 1-2/3")
            self.assertNotIn("location", response.headers)
            send = AsyncMock()
            await response(request().scope, AsyncMock(), send)
            self.assertEqual(send.await_args_list[1].args[0]["body"], b"bc")
            body.close.assert_called_once()
            with self.assertRaises(HTTPException) as error:
                await routes.get_file("id", request())
            self.assertEqual(error.exception.status_code, 404)
            s3.get_object.assert_called_once()

    async def test_count_once(self):
        with patch.object(routes, "redis_client", AsyncMock()) as cache:
            cache.set.side_effect = [True, None]
            await asyncio.gather(*(routes.count_download("ip", "file") for _ in range(2)))
            cache.set.assert_called_with("downloaded:ip:file", 1, nx=True, ex=3600)
            self.db.execute.assert_awaited_once()

    async def test_progress_edits_do_not_abort(self):
        msg = self.message(b"abc")
        status = AsyncMock()
        status.edit.side_effect = [RuntimeError(), RuntimeError(), True]
        with self.assertLogs(upload.log):
            await upload.process_upload(msg, status, self)
        self.assertIn("/file/", status.edit.await_args.args[0])
        self.assertEqual(self.db.execute.await_count, 2)

    async def test_queue_notice_failure(self):
        msg = self.message(b"abc")
        msg.reply.side_effect = [RuntimeError(), True]
        with self.assertLogs(upload.log):
            await upload.UploadManager().run(self, msg)
        self.assertIn("/file/", msg.reply.await_args.args[0])

    async def test_final_reply_fallback(self):
        msg = self.message(b"abc")
        status = AsyncMock()
        status.edit.side_effect = [True, True, RuntimeError()]
        with self.assertLogs(upload.log):
            await upload.process_upload(msg, status, self)
        self.assertIn("/file/", msg.reply.await_args.args[0])

    async def test_plain_link_fallback(self):
        msg = self.message(b"abc")
        msg.reply.side_effect = [RuntimeError(), True]
        with self.assertLogs(upload.log):
            await upload.deliver_link(msg, None, "formatted", "link")
        self.assertEqual(msg.reply.await_args.args[0], "link")

    async def test_delivery_failure_is_separate(self):
        msg = self.message(b"abc")
        status = AsyncMock()
        status.edit.side_effect = [True, True, RuntimeError()]
        msg.reply.side_effect = [status, RuntimeError(), RuntimeError()]
        with self.assertLogs(upload.log) as logs:
            await upload.UploadManager().run(self, msg)
        self.assertIn("Upload published", logs.output[-1])
        self.assertEqual(status.edit.await_count, 3)
        self.assertEqual(len(list(self.root.iterdir())), 1)

    async def test_short_flood_wait_and_connection_retry(self):
        for error in (upload.FloodWait(2), ConnectionError()):
            sender = AsyncMock(side_effect=[error, True])
            with patch.object(asyncio, "sleep", AsyncMock()) as sleep, self.assertLogs(upload.log):
                self.assertTrue(await upload.notify(sender, "link", final=True))
                sleep.assert_awaited_once()
            self.assertEqual(sender.await_count, 2)

    async def test_long_flood_wait_bounded(self):
        sender = AsyncMock(side_effect=upload.FloodWait(90))
        with self.assertLogs(upload.log), self.assertRaises(upload.FloodWait):
            await upload.notify(sender, "link", final=True)
        sender.assert_awaited_once()

    async def test_download_retry_restarts_file(self):
        calls = 0

        async def stream(message):
            nonlocal calls
            calls += 1
            yield b"a"
            if calls == 1:
                raise ConnectionError()
            yield b"b"

        with patch.object(asyncio, "sleep", AsyncMock()), self.assertLogs(upload.log):
            await upload.process_upload(self.message(b"ab"), AsyncMock(), SimpleNamespace(stream_media=stream))
        self.assertEqual(next(self.root.iterdir()).read_bytes(), b"ab")

    async def test_mismatched_sizes_and_limit(self):
        for declared in (1, 4, 1048577):
            msg = self.message(b"abc")
            msg.document.file_size = declared
            await upload.process_upload(msg, AsyncMock(), self)
        self.db.execute.assert_not_awaited()
        self.assertFalse(list(self.root.iterdir()))

    async def test_stream_stops_before_overrun(self):
        async def chunks(message):
            yield b"a"
            yield b"too much"
            self.fail("Read past the declared size")

        path = self.root / "payload"
        self.assertFalse(await upload.download(SimpleNamespace(stream_media=chunks), None, path, 2))
        self.assertEqual(path.read_bytes(), b"a")

    async def test_disk_reservations(self):
        free = upload.MIN_FREE_DISK_MB * upload.MIB + 5
        with patch.object(upload.shutil, "disk_usage", return_value=SimpleNamespace(free=free)):
            with upload.reserve_space(4):
                with self.assertRaises(OSError), upload.reserve_space(2):
                    self.fail("Reserved too much")
            self.assertEqual(upload.reserved_bytes, 0)

    async def test_admission_and_concurrency(self):
        gate = asyncio.Event()
        started = asyncio.Event()
        active = 0
        peak = 0

        async def blocked(*args):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            started.set()
            await gate.wait()
            active -= 1

        with patch.object(upload, "MAX_CONCURRENT_TRANSFERS", 1), patch.object(
            upload, "MAX_PENDING_UPLOADS", 1
        ), patch.object(upload, "process_upload", side_effect=blocked):
            manager = upload.UploadManager()
            await manager.upload_handler(self, self.message(b"a"))
            await asyncio.wait_for(started.wait(), 2)
            await manager.upload_handler(self, self.message(b"b"))
            rejected = self.message(b"c")
            await manager.upload_handler(self, rejected)
            self.assertIn("busy", rejected.reply.await_args.args[0])
            self.assertEqual(len(manager.tasks), 2)
            gate.set()
            await manager.close()
            self.assertEqual(peak, 1)
            self.assertFalse(manager.tasks)

    async def test_s3_cancel_keeps_file_until_worker_exits(self):
        started = asyncio.Event()
        release = threading.Event()
        loop = asyncio.get_running_loop()
        seen = []

        def worker(path, *args):
            loop.call_soon_threadsafe(started.set)
            release.wait(4)
            seen.append(Path(path).read_bytes())

        with patch.object(upload, "STORAGE_BACKEND", "s3"), patch.object(
            upload, "s3", Mock(upload_file=worker)
        ), patch.object(upload, "discard_pending", AsyncMock(return_value=True)) as discard:
            task = asyncio.create_task(upload.process_upload(self.message(b"abc"), AsyncMock(), self))
            try:
                await asyncio.wait_for(started.wait(), 2)
                task.cancel()
                await asyncio.sleep(0)
                self.assertFalse(task.done())
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            discard.assert_awaited_once()
            self.assertEqual(seen, [b"abc"])
            self.assertFalse(list(self.root.iterdir()))

    async def test_publication_failure_claims_pending(self):
        for backend in ("local", "s3"):
            self.db.execute.side_effect = ["INSERT 0 1", RuntimeError("publication")]
            with patch.object(upload, "STORAGE_BACKEND", backend), patch.object(
                upload, "s3", Mock()
            ), patch.object(upload, "discard_pending", AsyncMock(return_value=True)) as discard:
                with self.assertRaisesRegex(RuntimeError, "publication"):
                    await upload.process_upload(self.message(b"abc"), AsyncMock(), self)
                discard.assert_awaited_once()

    async def test_cleanup_does_not_replace_database_error(self):
        self.db.execute.side_effect = ["INSERT 0 1", RuntimeError("publication")]
        with patch.object(upload, "discard_pending", side_effect=OSError()), self.assertLogs(upload.log):
            with self.assertRaises(upload.PublicationUncertain) as error:
                await upload.process_upload(self.message(b"abc"), AsyncMock(), self)
            self.assertEqual(str(error.exception.__cause__), "publication")

    async def test_lost_commit_response(self):
        self.db.execute.side_effect = ["INSERT 0 1", ConnectionError()]
        self.db.fetchval.return_value = True
        status = AsyncMock()
        with patch.object(upload, "discard_pending", AsyncMock(return_value=False)), self.assertLogs(upload.log):
            await upload.process_upload(self.message(b"abc"), status, self)
        self.assertIn("/file/", status.edit.await_args.args[0])
        self.assertEqual(next(self.root.iterdir()).read_bytes(), b"abc")

    async def test_backend_change_refused(self):
        self.db.fetchval.side_effect = ["legacy", True]
        with self.assertRaisesRegex(RuntimeError, "STORAGE_BACKEND"):
            await check_storage(self.db)
        self.db.fetchval.side_effect = ["different", False, True]
        with self.assertRaisesRegex(RuntimeError, "location changed"):
            await check_storage(self.db)

    def test_invalid_configuration(self):
        with patch.dict(os.environ, MAX_FILE_MB="4096MB"), self.assertRaisesRegex(RuntimeError, "MAX_FILE_MB"):
            env_int("MAX_FILE_MB")

    async def test_saturated_uploads_leave_command_worker_available(self):
        from bot.bot import create_bot
        from pyrogram import enums, types
        from pyrogram.handlers import MessageHandler

        client = await create_bot()
        client.me = SimpleNamespace(username="testbot", usernames=[])
        client.workers = 1
        dispatcher = client.dispatcher
        chat = types.Chat(id=1, type=enums.ChatType.PRIVATE)
        user = types.User(id=1)
        gate = asyncio.Event()

        async def dispatch(message):
            message.reply = AsyncMock()
            dispatcher.update_parsers[str] = AsyncMock(return_value=(message, MessageHandler))
            await dispatcher.updates_queue.put(("update", {}, {}))
            await asyncio.wait_for(dispatcher.updates_queue.join(), 3)

        async def blocked(*args):
            await gate.wait()

        with patch.object(upload, "process_upload", side_effect=blocked), patch.object(
            upload, "MAX_PENDING_UPLOADS", 0
        ):
            await dispatcher.start()
            try:
                for index in range(upload.MAX_CONCURRENT_TRANSFERS):
                    await dispatch(types.Message(id=index, chat=chat, from_user=user, document=Mock()))
                self.assertEqual(len(client.uploads.tasks), upload.MAX_CONCURRENT_TRANSFERS)
                start = types.Message(id=22, chat=chat, from_user=user, text="/start")
                await dispatch(start)
                start.reply.assert_awaited_once()
                self.assertIn("/mode", start.reply.await_args.args[0])
            finally:
                gate.set()
                await client.uploads.close()
                await dispatcher.stop()

    async def test_temp_cleanup_failure_keeps_success(self):
        status = AsyncMock()
        with patch.object(TemporaryDirectory, "cleanup", side_effect=OSError()), self.assertLogs(upload.log):
            await upload.process_upload(self.message(b"abc"), status, self)
        self.assertIn("/file/", status.edit.await_args.args[0])

    async def test_s3_success(self):
        with patch.object(upload, "STORAGE_BACKEND", "s3"), patch.object(upload, "s3", Mock()) as bucket:
            await upload.process_upload(self.message(b"abc"), AsyncMock(), self)
            bucket.upload_file.assert_called_once()
            self.assertEqual(self.db.execute.await_args.args[-1], "s3")
            self.assertFalse(list(self.root.iterdir()))
