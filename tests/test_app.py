import base64
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

# The app picks its data folder on import, so point it at a temporary one first
os.environ['DATA_DIR'] = tempfile.mkdtemp()
os.environ.pop('ADMIN_PASSWORD', None)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as newtab

PNG = b'\x89PNG\r\n\x1a\n'


class AppTest(unittest.TestCase):
    def setUp(self):
        for folder in (os.path.dirname(newtab.DATA_FILE), newtab.UPLOAD_FOLDER):
            for name in os.listdir(folder):
                os.remove(os.path.join(folder, name))
        self.client = newtab.app.test_client()

    def add(self, name='Card', **extra):
        form = {'name': name, 'link_text[]': 'Go', 'link_url[]': 'https://example.com', **extra}
        return self.client.post('/admin/add', data=form)

    def data(self):
        return newtab.load_data()

    def names(self):
        return [s['name'] for s in self.data()['systems']]

    def test_pages_render(self):
        self.add('Quote \' " <b>')
        self.assertEqual(self.client.get('/').status_code, 200)
        self.assertEqual(self.client.get('/admin').status_code, 200)

    def test_settings_are_cleaned(self):
        self.client.post('/admin/settings', data={
            'search_enabled': 'on', 'search_base_url': 'javascript:alert(1)', 'search_width': '99999',
            'cards_per_row': 'x', 'status_enabled': 'on'})
        settings = self.data()['settings']
        self.assertEqual(settings['search_base_url'], newtab.DEFAULT_SETTINGS['search_base_url'])
        self.assertEqual(settings['search_width'], 1200)
        self.assertEqual(settings['cards_per_row'], 0)
        self.assertTrue(settings['status_enabled'])
        self.assertFalse(settings['footer_enabled'])

    def test_add_and_update_card(self):
        self.add('A', **{'link_url[]': 'example.com', 'tag_opacity': 'bad'})
        card = self.data()['systems'][0]
        self.assertEqual(card['links'], [{'text': 'Go', 'url': 'http://example.com'}])
        self.assertEqual((card['tag_opacity'], card['pages']), (80, ['default']))
        self.client.post('/admin/update/0', data={'name': 'B', 'preset_image': 'presets/aws.png'})
        self.client.post('/admin/update/0', data={'name': 'C'})
        self.assertEqual(self.data()['systems'][0]['image'], 'presets/aws.png')

    def test_link_text_is_optional(self):
        self.add(**{'link_text[]': ['', 'Docs', 'Unused', ''],
                    'link_url[]': ['https://www.example.com/a', 'docs.example.com', ' ', 'http://[bad']})
        self.assertEqual(self.data()['systems'][0]['links'], [
            {'text': 'example.com', 'url': 'https://www.example.com/a'},
            {'text': 'Docs', 'url': 'http://docs.example.com'},
            {'text': 'http://[bad', 'url': 'http://[bad'}])

    def test_add_another(self):
        self.assertIn('add=1', self.add(add_another='1').location)
        self.assertNotIn('add=1', self.add().location)

    def test_return_url_stays_on_site(self):
        self.add()
        for url, ok in (('/?page=x', True), ('//evil.com', False), ('/\\evil.com', False), ('https://evil.com', False)):
            location = self.client.post('/admin/update/0', data={'name': 'A', 'return_url': url}).location
            self.assertEqual(location, '/?page=x&edit=1' if ok else '/admin?msg=card_updated')

    def test_uploads(self):
        self.add(image_file=(io.BytesIO(b'<script>'), 'x.html'))
        self.add(image_file=(io.BytesIO(PNG), '../x.png'))
        self.add(pasted_image='data:image/png;base64,' + base64.b64encode(PNG).decode())
        self.add(pasted_image='data:image/png;base64,***')
        images = [s['image'] for s in self.data()['systems']]
        self.assertEqual((images[0], images[3]), ('generic.png', 'generic.png'))
        for image in images[1:3]:
            response = self.client.get('/uploads/' + image)
            self.assertEqual(response.data, PNG)
            self.assertIn('sandbox', response.headers['Content-Security-Policy'])
            response.close()

    def test_large_pasted_image(self):
        content = b'x' * 2_000_000
        self.add(pasted_image='data:image/png;base64,' + base64.b64encode(content).decode())
        path = os.path.join(newtab.UPLOAD_FOLDER, self.data()['systems'][0]['image'])
        self.assertEqual(os.path.getsize(path), len(content))

    def test_reorder(self):
        for name in 'ABCD':
            self.add(name)
        self.assertEqual(self.client.post('/api/reorder', json={'order': [3, 1]}).status_code, 200)
        self.assertEqual(self.names(), ['A', 'D', 'C', 'B'])
        for bad in ([0, 0], [9], [-1], ['1'], None):
            self.assertEqual(self.client.post('/api/reorder', json={'order': bad}).status_code, 400)
        self.assertEqual(self.names(), ['A', 'D', 'C', 'B'])

    def page_names(self, page):
        systems = self.data()['systems']
        return ''.join(systems[i]['name'] for i in newtab.page_card_indexes(systems, page))

    def test_every_page_has_its_own_order(self):
        for name in ('x', 'y'):
            self.client.post('/admin/pages/add', data={'page_name': name})
        for name in 'ABCD':
            self.add(name, **{'assigned_pages[]': ['x', 'y'] if name != 'D' else ['y']})
        response = self.client.post('/api/reorder', json={'order': [2, 0], 'page': 'x'})
        self.assertEqual(response.json['order'], [2, 1, 0])
        self.assertEqual((self.page_names('x'), self.page_names('y')), ('CBA', 'ABCD'))
        self.assertEqual(self.names(), list('ABCD'))
        html = self.client.get('/?page=x').text
        ids = [s['id'] for s in self.data()['systems']]
        self.assertLess(html.index(f'data-id="{ids[2]}"'), html.index(f'data-id="{ids[0]}"'))
        for order, page in (([3, 0], 'x'), ([0, 0], 'x'), ([0], 'nope'), ([0], ['x'])):
            self.assertEqual(self.client.post('/api/reorder', json={'order': order, 'page': page}).status_code, 400)

        # A new card comes last, a copy comes after its original, an edited card stays in place
        self.add('E', **{'assigned_pages[]': 'x'})
        self.client.post('/admin/duplicate/2')
        self.client.post('/admin/update/2', data={'name': 'c', 'assigned_pages[]': 'x'})
        self.assertEqual(self.page_names('x'), 'cC (Copy)BAE')
        self.client.post('/admin/pages/delete/x')
        self.assertFalse(any('x' in s.get('page_order', {}) for s in self.data()['systems']))

    def test_drag_from_an_outdated_page(self):
        for name in 'ABC':
            self.add(name)
        ids = [s['id'] for s in self.data()['systems']]
        old = newtab.cards_version(self.data()['systems'])
        # Meanwhile, another window changes a card, deletes one and adds one
        self.client.post('/admin/update/0', data={'name': 'a', 'front_color': '#123456'})
        self.client.post('/admin/delete/1')
        self.add('D')
        response = self.client.post('/api/reorder', json={'order': [ids[2], ids[1], ids[0]], 'page': 'default', 'version': old})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.page_names('default'), 'CaD')
        self.assertNotIn('version', response.json)
        self.assertIn('stale', self.client.post('/admin/delete/0', data={'version': old}).location)
        for bad in ([ids[0], ids[0]], ['x', 1]):
            self.assertEqual(self.client.post('/api/reorder', json={'order': bad, 'page': 'default'}).status_code, 400)

    def test_cards_without_id_get_a_stable_one(self):
        with open(newtab.DATA_FILE, 'w') as f:
            json.dump({'systems': [{'name': 'Same'}, {'name': 'Same'}, {'name': 'X', 'id': 'x'}, {'name': 'Y', 'id': 'x'}]}, f)
        ids = [s['id'] for s in self.data()['systems']]
        self.assertEqual(len(set(ids)), 4)
        self.assertEqual(ids, [s['id'] for s in self.data()['systems']])
        self.client.post('/api/reorder', json={'order': ids[::-1], 'page': 'default'})
        self.client.post('/admin/update/0', data={'name': 'Renamed'})
        self.client.post('/admin/duplicate/0')
        after = [s['id'] for s in self.data()['systems']]
        self.assertEqual([after[0], *after[2:]], ids)
        self.assertEqual(len(set(after)), 5)

    def test_parts_of_a_card_can_be_hidden(self):
        self.add('Visible', tag='mytag')
        html = self.client.get('/').text
        for part in ('class="card-title"', '<img', 'mytag'):
            self.assertIn(part, html)
        self.assertNotIn('no-flip', html)
        off = {name: 'off' for name in ('show_name', 'show_logo', 'show_tags', 'flip_enabled')}
        self.client.post('/admin/update/0', data={'name': 'Visible', 'tag': 'mytag', 'link_text[]': 'Go',
                                                  'link_url[]': 'https://example.com', **off})
        html = self.client.get('/').text
        for part in ('class="card-title"', '<img', 'mytag'):
            self.assertNotIn(part, html)
        self.assertIn('no-flip', html)
        self.client.post('/admin/bulk_style', data={'bulk_action': 'all', **off, 'show_name': ['off', 'on']})
        self.assertIn('class="card-title"', self.client.get('/').text)

    def test_service_status(self):
        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                code = {'/ok': 200, '/login': 401, '/broken': 500}.get(self.path)
                if self.path == '/only-get':
                    code = 200 if self.command == 'GET' else 501
                self.send_response(code)
                self.end_headers()
            do_GET = do_HEAD = answer

            def log_message(self, *args):
                pass

        server = HTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f'http://127.0.0.1:{server.server_port}'
        expected = {base + '/ok': True, base + '/login': True, base + '/only-get': True, base + '/broken': False,
                    'http://127.0.0.1:1': False, 'http://127.0.0.1:bad': False}
        for url in (*expected, 'mailto:a@example.com'):
            self.add(**{'link_url[]': url})
        self.add(**{'link_url[]': base + '/hidden', 'show_status': 'off'})

        self.assertEqual(set(self.client.get('/status').json), set(expected))
        for _ in range(200):
            result = self.client.get('/status').json
            if None not in result.values():
                break
            time.sleep(0.05)
        self.assertEqual(result, expected)
        self.assertEqual(self.client.get('/').text.count('class="status-dot'), len(expected))
        self.assertEqual(self.client.get('/status?page=other').json, {})

        # Every link of a card is checked on its own
        self.client.post('/admin/pages/add', data={'page_name': 'multi'})
        links = [base + '/ok', base + '/broken', 'mailto:a@example.com', base + '/ok']
        self.add(**{'link_text[]': ['a', 'b', 'c', 'd'], 'link_url[]': links, 'assigned_pages[]': 'multi'})
        self.assertEqual(self.client.get('/status?page=multi').json, {base + '/ok': True, base + '/broken': False})
        self.assertEqual(self.client.get('/?page=multi').text.count('class="link-dot'), 3)

        self.client.post('/admin/settings', data={})
        self.assertEqual(self.client.get('/status').json, {})
        self.assertNotIn('class="status-dot', self.client.get('/').text)

    def test_apply_only_changed_look_to_all(self):
        self.add('A', front_color='#111111', back_color='#222222')
        self.add('B', front_color='#333333', back_color='#444444')
        form = {'bulk_action': 'all', 'front_color': '#0000ff', 'title_bg_color': '#ff0000'}
        self.client.post('/admin/bulk_style', data={**form, 'changed': 'title_bg_color,name'})
        cards = self.data()['systems']
        self.assertEqual([c['front_color'] for c in cards], ['#111111', '#333333'])
        self.assertEqual([c['back_color'] for c in cards], ['#222222', '#444444'])
        self.assertEqual([c['title_bg_color'] for c in cards], ['#ff0000'] * 2)
        self.assertEqual(self.names(), ['A', 'B'])
        self.client.post('/admin/bulk_style', data=form)
        self.assertEqual([c['front_color'] for c in self.data()['systems']], ['#0000ff'] * 2)

    def test_pages(self):
        for name in ('עבודה', 'Dev', 'dev', '!!!'):
            self.client.post('/admin/pages/add', data={'page_name': name})
        self.assertEqual([p['id'] for p in self.data()['pages']], ['default', 'עבודה', 'dev', 'dev-2', 'page'])
        self.assertEqual(self.client.get('/', query_string={'page': 'עבודה'}).status_code, 200)
        self.add(**{'assigned_pages[]': 'dev'})
        self.client.post('/admin/pages/delete/dev')
        self.assertEqual(self.data()['systems'][0]['pages'], ['default'])

    def test_rename_and_reorder_pages(self):
        for name in ('A', 'B'):
            self.client.post('/admin/pages/add', data={'page_name': name})
        self.add(**{'assigned_pages[]': 'a'})
        self.assertEqual(self.client.post('/api/pages/reorder', json={'order': ['b', 'default', 'a']}).status_code, 200)
        self.client.post('/admin/pages/rename/a', data={'page_name': 'ראשי'})
        self.client.post('/admin/pages/rename/b', data={'page_name': '  '})
        expected = [('b', 'B'), ('default', 'Home'), ('a', 'ראשי')]
        self.assertEqual([(p['id'], p['name']) for p in self.data()['pages']], expected)
        for bad in (['a', 'b'], ['a', 'b', 'x'], ['a', 'a', 'b', 'default'], [1, 2, 3], None):
            self.assertEqual(self.client.post('/api/pages/reorder', json={'order': bad}).status_code, 400)
        self.assertEqual([(p['id'], p['name']) for p in self.data()['pages']], expected)
        self.assertEqual(self.data()['systems'][0]['pages'], ['a'])

    def test_outdated_page_cannot_change_cards(self):
        self.add('A')
        self.add('B')
        old = newtab.cards_version(self.data()['systems'])
        response = self.client.post('/api/reorder', json={'order': [1, 0], 'version': old})
        for action in ('delete', 'duplicate', 'update'):
            self.assertIn('stale', self.client.post(f'/admin/{action}/0', data={'name': 'X', 'version': old}).location)
        self.assertEqual(self.client.post('/api/reorder', json={'order': [1, 0], 'version': old}).status_code, 409)
        self.assertEqual(self.names(), ['B', 'A'])
        self.client.post('/admin/delete/0', data={'version': response.json['version']})
        self.assertEqual(self.names(), ['A'])

    def test_damaged_file_uses_backup(self):
        self.add('A')
        self.add('B')
        with open(newtab.DATA_FILE, 'w') as f:
            f.write('{"broken')
        with self.assertLogs(newtab.app.logger):
            self.assertEqual(self.names(), ['A'])
            self.add('C')
        self.assertEqual(self.names(), ['A', 'C'])
        self.assertTrue(any('.damaged-' in n for n in os.listdir(os.path.dirname(newtab.DATA_FILE))))

    def test_export_and_import(self):
        self.add('A')
        exported = self.client.get('/admin/export').data
        self.add('B')
        for bad in (b'nope', b'{}', b'{"systems": [1]}', b'{"systems": [{"name": "x", "links": [{}]}]}', b'\xff'):
            response = self.client.post('/admin/import', data={'data_file': (io.BytesIO(bad), 'x.json')})
            self.assertIn('failed', response.location)
        self.assertEqual(self.names(), ['A', 'B'])
        self.client.post('/admin/import', data={'data_file': (io.BytesIO(exported), 'x.json')})
        self.assertEqual(self.data(), json.loads(exported))

    def test_password(self):
        with mock.patch.dict(os.environ, {'ADMIN_PASSWORD': 'test-pass'}):
            self.assertEqual(self.client.get('/').status_code, 200)
            for path in ('/admin', '/admin/export'):
                self.assertEqual(self.client.get(path).status_code, 401)
            self.assertEqual(self.client.post('/api/reorder', json={'order': []}).status_code, 401)
            self.assertEqual(self.client.get('/admin', auth=('admin', 'wrong')).status_code, 401)
            self.assertEqual(self.client.get('/admin', auth=('admin', 'test-pass')).status_code, 200)

    def test_cross_site_post_is_blocked(self):
        response = self.client.post('/admin/pages/add', data={'page_name': 'x'}, headers={'Sec-Fetch-Site': 'cross-site'})
        self.assertEqual(response.status_code, 403)


if __name__ == '__main__':
    unittest.main()
