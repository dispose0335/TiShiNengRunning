import io
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

import tsnRunServer
from TiShiNengError import TiShiNengError
from tsnRunServer import TsnRunServer, TsnRunType, detect_image_extension, safe_face_file_stem


def make_image(fmt='JPEG', color=(200, 30, 30), size=(32, 32)):
    buf = io.BytesIO()
    Image.new('RGB', size, color).save(buf, format=fmt)
    return buf.getvalue()


class FakeResponse:
    def __init__(self, status_code=200, content=b'', headers=None):
        self.status_code = status_code
        self.content = content
        self.headers = headers or {}


class FakeHttpClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.requests = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    async def get(self, url):
        self.requests.append(url)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeFaceClient:
    def __init__(self, face_list):
        self.face_list = face_list

    async def listBasUserImageFace(self):
        return self.face_list


class TestFaceImageHelpers(unittest.TestCase):
    def test_detect_image_extension_uses_real_format(self):
        self.assertEqual(detect_image_extension(make_image('JPEG')), '.jpg')
        self.assertEqual(detect_image_extension(make_image('PNG')), '.png')
        self.assertEqual(detect_image_extension(make_image('GIF')), '.gif')
        self.assertEqual(detect_image_extension(make_image('BMP')), '.bmp')
        self.assertEqual(detect_image_extension(make_image('WEBP')), '.webp')

    def test_detect_image_extension_rejects_invalid_content(self):
        jpeg = make_image('JPEG')
        self.assertIsNone(detect_image_extension(b''))
        self.assertIsNone(detect_image_extension(b'<html>login required</html>'))
        self.assertIsNone(detect_image_extension(jpeg[:len(jpeg) // 2]))

    def test_safe_face_file_stem(self):
        self.assertEqual(safe_face_file_stem('../avatar/1'), 'avatar1')
        self.assertEqual(safe_face_file_stem('id_2024-01'), 'id_2024-01')
        self.assertEqual(safe_face_file_stem('...'), 'face')
        self.assertEqual(safe_face_file_stem(''), 'face')


class TestGetFaceImage(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old_cwd = os.getcwd()
        os.chdir(self._tmp.name)
        self.face_dir = Path('face_images') / '10' / '20'
        self.face_dir.mkdir(parents=True)
        self.server = TsnRunServer(1, 1.0, TsnRunType.sumRun)
        self.server.accountModel = SimpleNamespace(school_id=10, user_id=20)

    def tearDown(self):
        os.chdir(self._old_cwd)
        self._tmp.cleanup()

    async def test_uses_valid_cached_image_and_ignores_broken_files(self):
        png = make_image('PNG')
        (self.face_dir / 'good.png').write_bytes(png)
        (self.face_dir / 'broken.jpg').write_bytes(b'<html>not an image</html>')
        (self.face_dir / 'notes.txt').write_text('hello', encoding='utf-8')
        self.server.tsnClient = None

        with patch.object(tsnRunServer.httpx, 'AsyncClient', side_effect=AssertionError('不应联网')):
            result = await self.server.getFaceImage()

        self.assertEqual(result, png)

    async def test_downloads_without_extension_and_follows_redirects(self):
        jpeg = make_image('JPEG')
        stale = self.face_dir / 'stale.jpg'
        stale.write_bytes(b'broken cache')
        fake_http = FakeHttpClient([FakeResponse(200, jpeg, {'content-type': 'image/jpeg'})])
        created_kwargs = []

        def fake_async_client(*args, **kwargs):
            created_kwargs.append(kwargs)
            return fake_http

        self.server.tsnClient = FakeFaceClient([
            {'id': '../avatar/1', 'imageRouteUrl': 'https://example.test/face/download?id=1'},
        ])
        with patch.object(tsnRunServer.httpx, 'AsyncClient', side_effect=fake_async_client):
            result = await self.server.getFaceImage()

        self.assertEqual(result, jpeg)
        self.assertEqual(fake_http.requests, ['https://example.test/face/download?id=1'])
        self.assertTrue(created_kwargs[0]['follow_redirects'])
        self.assertEqual(created_kwargs[0]['timeout'], 30.0)
        saved = self.face_dir / 'avatar1.jpg'
        self.assertEqual(saved.read_bytes(), jpeg)
        self.assertEqual([path.name for path in self.face_dir.iterdir() if path.suffix != '.tmp'], ['avatar1.jpg', 'stale.jpg'])
        self.assertFalse(list(self.face_dir.glob('*.tmp')))

    async def test_protocol_relative_url_and_content_sniffed_format(self):
        png = make_image('PNG')
        fake_http = FakeHttpClient([FakeResponse(200, png, {'content-type': 'text/plain'})])
        self.server.tsnClient = FakeFaceClient([
            {'id': 'pic', 'imageRouteUrl': '//cdn.example.test/no-ext-path'},
        ])
        with patch.object(tsnRunServer.httpx, 'AsyncClient', return_value=fake_http):
            result = await self.server.getFaceImage()

        self.assertEqual(result, png)
        self.assertEqual(fake_http.requests, ['https://cdn.example.test/no-ext-path'])
        self.assertEqual((self.face_dir / 'pic.png').read_bytes(), png)
        self.assertEqual(sorted(path.name for path in self.face_dir.iterdir()), ['pic.png'])

    async def test_skips_bad_responses_until_a_valid_image_is_saved(self):
        jpeg = make_image('JPEG')
        webp = make_image('WEBP')
        fake_http = FakeHttpClient([
            FakeResponse(404, b'not found', {'content-type': 'text/html'}),
            FakeResponse(200, b'<html>captive portal</html>', {'content-type': 'text/html'}),
            FakeResponse(200, jpeg[:len(jpeg) // 2], {'content-type': 'image/jpeg'}),
            RuntimeError('connection reset'),
            FakeResponse(200, webp, {'content-type': 'application/octet-stream'}),
        ])
        self.server.tsnClient = FakeFaceClient([
            {'id': 'missing', 'imageRouteUrl': 'https://example.test/404'},
            {'id': 'portal', 'imageRouteUrl': 'https://example.test/portal'},
            {'id': 'truncated', 'imageRouteUrl': 'https://example.test/truncated'},
            {'id': 'reset', 'imageRouteUrl': 'https://example.test/reset'},
            {'id': '', 'imageRouteUrl': 'https://example.test/face'},
        ])
        with patch.object(tsnRunServer.httpx, 'AsyncClient', return_value=fake_http):
            result = await self.server.getFaceImage()

        self.assertEqual(result, webp)
        self.assertEqual(len(fake_http.requests), 5)
        self.assertEqual([path.name for path in self.face_dir.iterdir()], ['face_4.webp'])
        self.assertFalse(list(self.face_dir.glob('*.tmp')))

    async def test_raises_download_error_when_no_valid_image(self):
        fake_http = FakeHttpClient([
            FakeResponse(200, b'<html>expired</html>', {'content-type': 'text/html'}),
            FakeResponse(500, b'', {'content-type': 'application/json'}),
        ])
        self.server.tsnClient = FakeFaceClient([
            {'id': 'a', 'imageRouteUrl': 'https://example.test/a'},
            {'id': 'b', 'imageRouteUrl': 'https://example.test/b'},
        ])
        with patch.object(tsnRunServer.httpx, 'AsyncClient', return_value=fake_http):
            with self.assertRaises(TiShiNengError) as ctx:
                await self.server.getFaceImage()

        self.assertEqual(ctx.exception.code, 20003)
        self.assertEqual(list(self.face_dir.iterdir()), [])

    async def test_face_list_errors_keep_original_codes(self):
        self.server.tsnClient = FakeFaceClient(None)
        with self.assertRaises(TiShiNengError) as ctx:
            await self.server.getFaceImage()
        self.assertEqual(ctx.exception.code, 20001)

        self.server.tsnClient = FakeFaceClient([])
        with self.assertRaises(TiShiNengError) as ctx:
            await self.server.getFaceImage()
        self.assertEqual(ctx.exception.code, 20001)


if __name__ == '__main__':
    unittest.main()
