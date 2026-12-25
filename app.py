from flask import Flask, Response, render_template, request, redirect, url_for, send_from_directory, jsonify
from flasgger import Swagger
import base64
import binascii
import copy
import hashlib
import hmac
import http.client
import json
import os
import re
import shutil
import ssl
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, urlsplit

app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024
app.config['MAX_FORM_MEMORY_SIZE'] = 16 * 1024 * 1024  # pasted images arrive as a form field

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.abspath(os.environ.get('DATA_DIR', os.path.join(BASE_DIR, 'data')))
DATA_FILE = os.path.join(DATA_DIR, 'database', 'data.json')
BACKUP_FILE = DATA_FILE + '.bak'
UPLOAD_FOLDER = os.path.join(DATA_DIR, 'uploads')
PRESETS_FILE = os.path.join(BASE_DIR, 'config', 'presets.json')
IMAGE_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp', 'svg', 'ico', 'bmp', 'avif'}

# Swagger Configuration
app.config['SWAGGER'] = {
    'title': 'NewTab Dashboard API',
    'uiversion': 3
}
swagger_config = Swagger.DEFAULT_CONFIG.copy()
swagger_config['specs_route'] = '/swagger/'
swagger = Swagger(app, config=swagger_config)

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(os.path.dirname(DATA_FILE), exist_ok=True)

@app.before_request
def protect_admin():
    """Block cross-site writes, and ask for a password when ADMIN_PASSWORD is set"""
    if request.method == 'POST' and request.headers.get('Sec-Fetch-Site') == 'cross-site':
        return Response('Cross-site request blocked', 403)

    password = os.environ.get('ADMIN_PASSWORD')
    if not password or not (request.path.startswith('/admin') or request.path.startswith('/api/')):
        return None
    username = os.environ.get('ADMIN_USERNAME', 'admin')
    auth = request.authorization
    if auth and auth.type == 'basic':
        user_ok = hmac.compare_digest((auth.username or '').encode(), username.encode())
        password_ok = hmac.compare_digest((auth.password or '').encode(), password.encode())
        if user_ok and password_ok:
            return None
    return Response('Login required', 401, {'WWW-Authenticate': 'Basic realm="NewTab Admin", charset="UTF-8"'})

def normalize_data(data):
    """Bring saved data to the current format; raise ValueError if it is not NewTab data"""
    # Migration: old format (list) -> new format (dict)
    if isinstance(data, list):
        data = {'systems': data}
    if not isinstance(data, dict):
        raise ValueError('Not a NewTab data file')
    data.setdefault('pages', [{'id': 'default', 'name': 'Home'}])
    data.setdefault('systems', [])
    data.setdefault('presets', [])
    data.setdefault('settings', {})
    for key in ('pages', 'systems', 'presets'):
        if not isinstance(data[key], list) or not all(isinstance(item, dict) for item in data[key]):
            raise ValueError(f'"{key}" must be a list of objects')
    if not isinstance(data['settings'], dict):
        raise ValueError('"settings" must be an object')
    if not all(isinstance(p.get('id'), str) and isinstance(p.get('name'), str) for p in data['pages']):
        raise ValueError('Every page needs an id and a name')
    if not any(p['id'] == 'default' for p in data['pages']):
        data['pages'].insert(0, {'id': 'default', 'name': 'Home'})
    for system in data['systems']:
        if not isinstance(system.get('name'), str):
            raise ValueError('Every card needs a name')
        system.setdefault('image', 'generic.png')
        system.setdefault('links', [])
        system.setdefault('pages', ['default'])
        if not isinstance(system['image'], str) or not isinstance(system['pages'], list):
            raise ValueError(f'Card "{system["name"]}" is not valid')
        page_order = system.get('page_order', {})
        if not isinstance(page_order, dict) or not all(type(place) is int for place in page_order.values()):
            raise ValueError(f'Card "{system["name"]}" has an order that is not valid')
        if not isinstance(system['links'], list) or not all(
                isinstance(link, dict) and isinstance(link.get('text'), str) and isinstance(link.get('url'), str)
                for link in system['links']):
            raise ValueError(f'Card "{system["name"]}" has links that are not valid')
    add_card_ids(data['systems'])
    return data

def add_card_ids(systems):
    """Give an id to cards from older versions. It is computed from the card, so it stays the same
    on every load until the next save writes it to the file."""
    used = set()
    for i, system in enumerate(systems):
        card_id = system.get('id')
        if not isinstance(card_id, str) or not card_id or card_id in used:
            text = json.dumps([i, system['name'], system['links']])
            card_id = hashlib.sha256(text.encode()).hexdigest()[:16]
            system['id'] = card_id
        used.add(card_id)

def read_data_file(path):
    with open(path, 'r', encoding='utf-8') as f:
        return normalize_data(json.load(f))

def load_data():
    if os.path.exists(DATA_FILE):
        # If the data file is damaged, use the copy from before the last save
        for path in (DATA_FILE, BACKUP_FILE):
            try:
                return read_data_file(path)
            except (OSError, ValueError) as e:
                app.logger.error('Could not read %s: %s', path, e)
    return normalize_data({})

def load_presets():
    """Load presets from presets.json file"""
    try:
        with open(PRESETS_FILE, 'r', encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        app.logger.error('Could not read presets: %s', e)
        return []

def save_data(data):
    """Write to a temporary file first, so a crash cannot leave a half-written data file"""
    if os.path.exists(DATA_FILE):
        try:
            read_data_file(DATA_FILE)
            shutil.copy2(DATA_FILE, BACKUP_FILE)
        except ValueError:
            # Keep the damaged file for manual recovery, and keep the good backup
            shutil.copy2(DATA_FILE, f'{DATA_FILE}.damaged-{int(time.time())}')
    temp_file = f'{DATA_FILE}.{uuid.uuid4().hex}.tmp'
    with open(temp_file, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=4)
        f.flush()
        os.fsync(f.fileno())
    os.replace(temp_file, DATA_FILE)

DEFAULT_SETTINGS = {
    'search_enabled': True,
    'search_base_url': 'https://www.google.com/search?q=',
    'search_placeholder': 'Google Search',
    'search_width': 600,
    'footer_enabled': True,
    'footer_text': 'Made with Love by DevOps Team',
    'cards_per_row': 0,
    'status_enabled': True,
    'default_card_style': {},
}

def get_settings(data):
    """Return the saved settings with defaults filled in for missing keys"""
    return {**DEFAULT_SETTINGS, **data.get('settings', {})}

def parse_int(value, low, high, fallback):
    """Parse an integer and keep it inside [low, high]; use fallback if it is not a number"""
    try:
        return max(low, min(high, int(value)))
    except (ValueError, TypeError):
        return fallback

def cards_version(systems):
    """A short code that changes whenever the cards change"""
    return hashlib.sha256(json.dumps(systems, sort_keys=True).encode()).hexdigest()[:16]

def page_card_indexes(systems, page_id):
    """The positions of the cards of one page, in the order of that page.
    Cards without a place on the page come last, in the order of the main list."""
    indexes = [i for i, s in enumerate(systems) if page_id in s['pages']]
    return sorted(indexes, key=lambda i: (systems[i].get('page_order', {}).get(page_id, float('inf')), i))

def is_stale(systems, version):
    """Cards are addressed by position, so refuse a request made from an outdated page.
    Requests without a version (such as API scripts) are accepted."""
    return bool(version) and version != cards_version(systems)

def back_to_admin(message):
    return redirect(url_for('admin', msg=message))

# ========== SERVICE STATUS ==========
STATUS_MAX_AGE = 50  # seconds before an address is checked again
STATUS_TIMEOUT = 5
status_results = {}  # address -> (time of the check, True when the service answered)
status_running = set()
status_lock = threading.Lock()
status_pool = ThreadPoolExecutor(max_workers=32)

# Many internal services use a self-signed certificate. The check sends no private data,
# so it only needs to know that something answers.
status_ssl_context = ssl.create_default_context()
status_ssl_context.check_hostname = False
status_ssl_context.verify_mode = ssl.CERT_NONE

def status_urls(system):
    """The links of a card that can be checked, each one on its own"""
    if not system.get('show_status', True):
        return []
    return [link['url'] for link in system['links'] if re.match(r'https?://', link['url'], re.IGNORECASE)]

def service_answers(url):
    """True when the server gives any answer except a server error. A login page or a redirect also counts."""
    try:
        parts = urlsplit(url)
        path = quote(parts.path or '/', safe="/%:=&~+!$,;'@()*")
        if parts.query:
            path += '?' + quote(parts.query, safe="/%:=&~+!$,;'@()*?")
        # HEAD is the lightest request, but some servers do not support it
        for method in ('HEAD', 'GET'):
            if parts.scheme.lower() == 'https':
                connection = http.client.HTTPSConnection(parts.hostname, parts.port, timeout=STATUS_TIMEOUT,
                                                         context=status_ssl_context)
            else:
                connection = http.client.HTTPConnection(parts.hostname, parts.port, timeout=STATUS_TIMEOUT)
            try:
                connection.request(method, path, headers={'User-Agent': 'NewTab status check'})
                if connection.getresponse().status < 500:
                    return True
            except http.client.HTTPException:
                pass
            finally:
                connection.close()
    except (OSError, ValueError, http.client.HTTPException):
        pass
    return False

def run_status_check(url):
    answers = False
    try:
        answers = service_answers(url)
    finally:
        with status_lock:
            status_results[url] = (time.monotonic(), answers)
            status_running.discard(url)

def get_status(url):
    """Return the last known result, or None while the first check runs. Checks run in the background,
    so a slow service never delays the site."""
    with status_lock:
        checked, answers = status_results.get(url, (None, None))
        age = float('inf') if checked is None else time.monotonic() - checked
        if age > STATUS_MAX_AGE and url not in status_running:
            status_running.add(url)
            status_pool.submit(run_status_check, url)
        # After a long time without visitors the old result says nothing
        return answers if age < STATUS_MAX_AGE * 4 else None

def slugify(text):
    # \w keeps letters of every language, so a Hebrew page name gets a real id
    return re.sub(r'[\W_]+', '-', text.lower()).strip('-')

def clean_url(url):
    """Add http:// to addresses typed without it; otherwise they open inside this site"""
    url = url.strip()
    if not url or re.match(r'([a-z][a-z0-9+.-]*://|mailto:|tel:|/|#)', url, re.IGNORECASE):
        return url
    return 'http://' + url

def link_label(url):
    """A readable text for a link that was saved without one"""
    try:
        host = urlsplit(url).hostname
    except ValueError:
        host = None
    return re.sub(r'^www\.', '', host) if host else url

def save_image(content, extension):
    filename = f'{uuid.uuid4()}.{extension}'
    with open(os.path.join(UPLOAD_FOLDER, filename), 'wb') as f:
        f.write(content)
    return filename

def get_submitted_image(current):
    """Return the image chosen in the card form, or the current one if nothing valid was sent"""
    pasted = re.match(r'data:image/([a-z0-9.+-]+);base64,(.+)', request.form.get('pasted_image', ''), re.DOTALL)
    if pasted:
        extension = {'jpeg': 'jpg', 'svg+xml': 'svg', 'x-icon': 'ico',
                     'vnd.microsoft.icon': 'ico'}.get(pasted[1], pasted[1])
        if extension in IMAGE_EXTENSIONS:
            try:
                return save_image(base64.b64decode(pasted[2], validate=True), extension)
            except binascii.Error:
                pass

    file = request.files.get('image_file')
    if file and file.filename:
        extension = file.filename.rsplit('.', 1)[-1].lower()
        if extension in IMAGE_EXTENSIONS:
            return save_image(file.read(), extension)

    return request.form.get('preset_image') or current

def form_flag(name):
    """Read an on/off switch. The form always sends "off", and also "on" when the box is checked,
    so a script that does not know the switch leaves it on."""
    values = request.form.getlist(name)
    return not values or 'on' in values

def get_style_from_form():
    form = request.form
    return {
        'show_name': form_flag('show_name'),
        'show_logo': form_flag('show_logo'),
        'show_tags': form_flag('show_tags'),
        'show_status': form_flag('show_status'),
        'flip_enabled': form_flag('flip_enabled'),
        'tag_bg_color': form.get('tag_bg_color', '#0f172a'),
        'tag_opacity': parse_int(form.get('tag_opacity'), 0, 100, 80),
        'tag_position': form.get('tag_position', 'top-right'),
        'title_bg_enabled': form.get('title_bg_enabled') == 'on',
        'title_bg_color': form.get('title_bg_color', '#ffffff'),
        'title_bg_opacity': parse_int(form.get('title_bg_opacity'), 0, 100, 80),
        'title_text_light': form.get('title_text_light', '#1e293b'),
        'title_text_dark': form.get('title_text_dark', '#e2e8f0'),
        'image_mode': form.get('image_mode', 'fill'),
        'image_size': str(parse_int(form.get('image_size'), 20, 100, 80)),
        'back_color': form.get('back_color', '#000000'),
        'front_color': form.get('front_color', '#11161F'),
    }

def get_card_from_form(current_image='generic.png'):
    form = request.form
    links = []
    for text, url in zip(form.getlist('link_text[]'), form.getlist('link_url[]')):
        url = clean_url(url)
        if url:
            links.append({'text': text.strip() or link_label(url), 'url': url})
    return {
        'id': uuid.uuid4().hex,
        'name': form.get('name', '').strip() or 'New Card',
        'tags': [t.strip() for t in form.get('tag', '').split(',') if t.strip()],
        **get_style_from_form(),
        'image': get_submitted_image(current_image),
        'links': links,
        'pages': form.getlist('assigned_pages[]') or ['default'],
    }

@app.route('/')
def index():
    """
    Main dashboard page
    ---
    parameters:
      - name: page
        in: query
        type: string
        required: false
        default: default
        description: The ID of the page to display
    responses:
      200:
        description: Success
    """
    data = load_data()
    page_id = request.args.get('page', 'default')
    pages = data.get('pages', [])
    systems = data.get('systems', [])
    settings = get_settings(data)

    
    # The cards of this page in its own order, with their positions in the main list
    filtered = [{**systems[i], '_index': i, '_status_urls': status_urls(systems[i]) if settings['status_enabled'] else []}
                for i in page_card_indexes(systems, page_id)]
    
    current_page = next((p for p in pages if p['id'] == page_id), {'id': 'default', 'name': 'Home'})
    
    return render_template('index.html', systems=filtered, pages=pages, current_page=current_page, settings=settings,
                           cards_version=cards_version(systems))

@app.route('/status')
def status():
    """
    Show which links on the cards of a page answer
    ---
    parameters:
      - name: page
        in: query
        type: string
        default: default
        description: The ID of the page
    responses:
      200:
        description: For each address true (works), false (does not answer) or null (still checking)
    """
    data = load_data()
    if not get_settings(data)['status_enabled']:
        return jsonify({})
    page_id = request.args.get('page', 'default')
    # Only addresses of saved cards are checked, never an address from the request
    urls = {url for s in data['systems'] if page_id in s['pages'] for url in status_urls(s)}
    response = jsonify({url: get_status(url) for url in urls})
    response.headers['Cache-Control'] = 'no-store'
    return response

@app.route('/admin')
def admin():
    """
    Admin configuration page
    ---
    responses:
      200:
        description: Success
    """
    data = load_data()
    settings = get_settings(data)

    presets = sorted(load_presets(), key=lambda x: x['name'].lower())
    systems = data['systems']
    card_counts = {page['id']: sum(page['id'] in s['pages'] for s in systems) for page in data['pages']}
    return render_template('admin.html', pages=data['pages'], systems=systems, settings=settings, presets=presets,
                           card_counts=card_counts, cards_version=cards_version(systems))

@app.route('/admin/settings', methods=['POST'])
def update_settings():
    """
    Update global dashboard settings
    ---
    parameters:
      - name: search_enabled
        in: formData
        type: string
        enum: [on, off]
      - name: search_base_url
        in: formData
        type: string
      - name: search_placeholder
        in: formData
        type: string
      - name: search_width
        in: formData
        type: integer
      - name: footer_text
        in: formData
        type: string
    responses:
      302:
        description: Redirects back to admin page
    """
    data = load_data()
    settings = get_settings(data)
    form = request.form

    # An unchecked checkbox is not sent by the browser, so "missing" means off
    for key in ('search_enabled', 'footer_enabled', 'status_enabled'):
        settings[key] = form.get(key) == 'on'

    search_base_url = form.get('search_base_url', '').strip()
    if re.match(r'https?://', search_base_url, re.IGNORECASE):
        settings['search_base_url'] = search_base_url

    for key in ('search_placeholder', 'footer_text'):
        settings[key] = form.get(key, settings[key]).strip()

    settings['search_width'] = parse_int(form.get('search_width'), 300, 1200, settings['search_width'])
    settings['cards_per_row'] = parse_int(form.get('cards_per_row'), 0, 10, settings['cards_per_row'])

    # Leave out settings of features that no longer exist
    data['settings'] = {key: settings[key] for key in DEFAULT_SETTINGS}
    save_data(data)
    return redirect(url_for('admin', saved=1))

@app.route('/admin/bulk_style', methods=['POST'])
def bulk_style():
    """
    Save a look as the default for new cards, or apply it to all current cards
    ---
    parameters:
      - name: bulk_action
        in: formData
        type: string
        enum: [defaults, all]
      - name: changed
        in: formData
        type: string
        description: Only for "all". Names of the style fields to apply, separated by commas. Without it, all are applied.
    responses:
      302:
        description: Redirects back to admin page
    """
    data = load_data()
    action = request.form.get('bulk_action', 'defaults')
    
    style = get_style_from_form()
    
    if action == 'defaults':
        if 'settings' not in data:
            data['settings'] = {}
        data['settings']['default_card_style'] = style
    elif action == 'all':
        if 'changed' in request.form:
            changed = request.form['changed'].split(',')
            style = {key: value for key, value in style.items() if key in changed}
        for system in data.get('systems', []):
            system.update(style)
            
    save_data(data)
    return back_to_admin('default_style_saved' if action == 'defaults' else 'style_applied')

@app.route('/api/reorder', methods=['POST'])
def reorder():
    """
    Change the order of the cards on one page
    ---
    parameters:
      - name: body
        in: body
        schema:
          type: object
          properties:
            order:
              type: array
              description: >
                IDs of cards, in the new order; this needs "page". Cards left out keep their places, and IDs of cards
                that are no longer on the page are ignored. Positions of cards in the main list also work.
              items: {type: string}
            page:
              type: string
              description: The ID of the page. Without it, the main list itself is reordered.
            version:
              type: string
    responses:
      200:
        description: Success
      400:
        description: The order is not valid
      409:
        description: The cards were changed in another window
    """
    payload = request.get_json(silent=True)
    order = payload.get('order') if isinstance(payload, dict) else None
    data = load_data()
    systems = data['systems']

    stale = is_stale(systems, payload.get('version') if isinstance(payload, dict) else None)
    page_id = payload.get('page') if isinstance(payload, dict) else None
    current = range(len(systems)) if page_id is None else page_card_indexes(systems, page_id)
    if page_id is not None and isinstance(order, list) and order and all(isinstance(i, str) for i in order):
        # An id always means the same card, so the order is safe to use even from an outdated page
        places = {systems[i]['id']: i for i in current}
        order = [places[card_id] for card_id in order if card_id in places]
    elif stale:
        return jsonify({'success': False, 'error': 'The cards were changed in another window'}), 409

    # The order may hold only some of the cards; those cards trade places among themselves
    valid = (isinstance(order, list)
             and all(type(i) is int and i in current for i in order)
             and len(set(order)) == len(order))
    if not valid:
        return jsonify({'success': False, 'error': 'Invalid order'}), 400

    if page_id is not None:
        moved = iter(order)
        new_order = [next(moved) if i in order else i for i in current]
        for place, i in enumerate(new_order):
            systems[i].setdefault('page_order', {})[page_id] = place
        save_data(data)
        result = {'success': True, 'order': new_order, 'cards': [systems[i]['id'] for i in new_order]}
        # An outdated page keeps its old version, so it still cannot delete or edit a card by a wrong position
        if not stale:
            result['version'] = cards_version(systems)
        return jsonify(result)

    for target, card in zip(sorted(order), [systems[i] for i in order]):
        systems[target] = card
    save_data(data)
    return jsonify({'success': True, 'version': cards_version(systems)})

# ========== PAGE MANAGEMENT ==========
@app.route('/admin/pages/add', methods=['POST'])
def add_page():
    """
    Add a new dashboard page
    ---
    parameters:
      - name: page_name
        in: formData
        type: string
        required: true
        description: The display name of the page
    responses:
      302:
        description: Redirects back to admin page
    """
    data = load_data()
    name = request.form.get('page_name', '').strip()
    if name:
        base_id = page_id = slugify(name) or 'page'
        existing = {p['id'] for p in data['pages']}
        number = 2
        while page_id in existing:
            page_id = f'{base_id}-{number}'
            number += 1
        data['pages'].append({'id': page_id, 'name': name})
        save_data(data)
        return back_to_admin('page_added')
    return redirect(url_for('admin'))

@app.route('/admin/pages/delete/<page_id>', methods=['POST'])
def delete_page(page_id):
    """
    Delete a dashboard page
    ---
    parameters:
      - name: page_id
        in: path
        type: string
        required: true
        description: The ID of the page to delete
    responses:
      302:
        description: Redirects back to admin page
    """
    if page_id == 'default':
        return redirect(url_for('admin'))  # Cannot delete default
    data = load_data()
    data['pages'] = [p for p in data['pages'] if p['id'] != page_id]
    # Remove page from all systems
    for system in data['systems']:
        system.get('page_order', {}).pop(page_id, None)
        if page_id in system.get('pages', []):
            system['pages'].remove(page_id)
            # A card with no page would disappear from the dashboard
            if not system['pages']:
                system['pages'] = ['default']
    save_data(data)
    return back_to_admin('page_deleted')

# ========== SYSTEM MANAGEMENT ==========
@app.route('/admin/add', methods=['POST'])
def add_system():
    """
    Add a new system (card) to the dashboard
    ---
    parameters:
      - name: name
        in: formData
        type: string
        required: true
      - name: back_color
        in: formData
        type: string
      - name: front_color
        in: formData
        type: string
      - name: image_mode
        in: formData
        type: string
        enum: [fill, custom, cover, fit]
      - name: image_size
        in: formData
        type: integer
      - name: preset_image
        in: formData
        type: string
      - name: link_text[]
        in: formData
        type: array
        items: {type: string}
      - name: link_url[]
        in: formData
        type: array
        items: {type: string}
      - name: assigned_pages[]
        in: formData
        type: array
        items: {type: string}
    responses:
      302:
        description: Redirects back to admin page
    """
    data = load_data()
    data['systems'].append(get_card_from_form())
    save_data(data)
    if request.form.get('add_another'):
        return redirect(url_for('admin', msg='card_added', add=1))
    return back_to_admin('card_added')

@app.route('/admin/update/<int:id>', methods=['POST'])
def update_system(id):
    """
    Update an existing system (card)
    ---
    parameters:
      - name: id
        in: path
        type: integer
        required: true
        description: The index of the system to update
      - name: name
        in: formData
        type: string
        required: true
      - name: back_color
        in: formData
        type: string
      - name: front_color
        in: formData
        type: string
      - name: image_mode
        in: formData
        type: string
        enum: [fill, custom, cover, fit]
      - name: image_size
        in: formData
        type: integer
      - name: link_text[]
        in: formData
        type: array
        items: {type: string}
      - name: link_url[]
        in: formData
        type: array
        items: {type: string}
      - name: assigned_pages[]
        in: formData
        type: array
        items: {type: string}
    responses:
      302:
        description: Redirects back to admin page
    """
    data = load_data()
    systems = data.get('systems', [])
    if is_stale(systems, request.form.get('version')):
        return back_to_admin('stale')
    
    if 0 <= id < len(systems):
        old = systems[id]
        systems[id] = {**get_card_from_form(old['image']), 'id': old['id']}
        # Keep the place of the card on the pages it stays on
        page_order = {p: place for p, place in old.get('page_order', {}).items() if p in systems[id]['pages']}
        if page_order:
            systems[id]['page_order'] = page_order
        save_data(data)

        # Only go back to a page of this site
        return_url = request.form.get('return_url', '')
        if re.match(r'/(?![/\\])', return_url):
            separator = '&' if '?' in return_url else '?'
            return redirect(f"{return_url}{separator}edit=1")
        return back_to_admin('card_updated')
    return redirect(url_for('admin'))

@app.route('/admin/delete/<int:id>', methods=['POST'])
def delete_system(id):
    """
    Delete a system (card) from the dashboard
    ---
    parameters:
      - name: id
        in: path
        type: integer
        required: true
        description: The index of the system to delete
    responses:
      302:
        description: Redirects back to admin page
    """
    data = load_data()
    systems = data.get('systems', [])
    if is_stale(systems, request.form.get('version')):
        return back_to_admin('stale')
    if 0 <= id < len(systems):
        systems.pop(id)
        save_data(data)
        return back_to_admin('card_deleted')
    return redirect(url_for('admin'))

@app.route('/api/pages/reorder', methods=['POST'])
def reorder_pages():
    """
    Set the order of the dashboard pages
    ---
    parameters:
      - name: body
        in: body
        schema:
          type: object
          properties:
            order:
              type: array
              description: The IDs of all pages, in the new order
              items: {type: string}
    responses:
      200:
        description: Success
      400:
        description: The list does not match the existing pages
    """
    payload = request.get_json(silent=True)
    order = payload.get('order') if isinstance(payload, dict) else None
    data = load_data()
    pages = {page['id']: page for page in data['pages']}
    valid = (isinstance(order, list) and all(isinstance(i, str) for i in order)
             and sorted(order) == sorted(page['id'] for page in data['pages']))
    if not valid:
        return jsonify({'success': False, 'error': 'The pages were changed in another window'}), 400
    data['pages'] = [pages[i] for i in order]
    save_data(data)
    return jsonify({'success': True})

@app.route('/admin/pages/rename/<page_id>', methods=['POST'])
def rename_page(page_id):
    """
    Change the display name of a page; its ID and address stay the same
    ---
    parameters:
      - name: page_id
        in: path
        type: string
        required: true
      - name: page_name
        in: formData
        type: string
        required: true
    responses:
      302:
        description: Redirects back to admin page
    """
    data = load_data()
    name = request.form.get('page_name', '').strip()
    page = next((p for p in data['pages'] if p['id'] == page_id), None)
    if page and name:
        page['name'] = name
        save_data(data)
        return back_to_admin('page_renamed')
    return redirect(url_for('admin'))

@app.route('/admin/duplicate/<int:id>', methods=['POST'])
def duplicate_system(id):
    """
    Duplicate a system card
    ---
    parameters:
      - name: id
        in: path
        type: integer
        required: true
    responses:
      302:
        description: Redirects back to admin page
    """
    data = load_data()
    systems = data.get('systems', [])
    if is_stale(systems, request.form.get('version')):
        return back_to_admin('stale')
    if 0 <= id < len(systems):
        new_system = copy.deepcopy(systems[id])
        new_system['id'] = uuid.uuid4().hex
        new_system['name'] += ' (Copy)'
        systems.insert(id + 1, new_system)
        save_data(data)
        return back_to_admin('card_copied')
    return redirect(url_for('admin'))

@app.route('/uploads/<path:filename>')
def uploaded_file(filename):
    """
    Serve an uploaded image file
    ---
    parameters:
      - name: filename
        in: path
        type: string
        required: true
        description: The filename to serve
    responses:
      200:
        description: The image file
      404:
        description: File not found
    """
    response = send_from_directory(UPLOAD_FOLDER, filename)
    # An SVG can hold scripts; do not let them run if the file is opened directly
    response.headers['Content-Security-Policy'] = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response

@app.route('/admin/export')
def export_data():
    """
    Download all pages, cards and settings as a JSON file (uploaded images are not included)
    ---
    responses:
      200:
        description: The JSON file
    """
    return Response(json.dumps(load_data(), indent=4), mimetype='application/json',
                    headers={'Content-Disposition': 'attachment; filename=newtab-backup.json'})

@app.route('/admin/import', methods=['POST'])
def import_data():
    """
    Replace all pages, cards and settings with an exported JSON file
    ---
    parameters:
      - name: data_file
        in: formData
        type: file
        required: true
    responses:
      302:
        description: Redirects back to admin page
    """
    file = request.files.get('data_file')
    try:
        data = json.loads(file.read()) if file else None
        # A list is the old format; a dict must at least hold cards, so an unrelated file is refused
        if not isinstance(data, list) and not (isinstance(data, dict) and 'systems' in data):
            raise ValueError('Not a NewTab data file')
        data = normalize_data(data)
    except ValueError:
        return redirect(url_for('admin', import_result='failed'))
    save_data(data)
    return redirect(url_for('admin', import_result='ok'))

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 8585))
    # Debug mode lets anyone who can reach the site run code, so it is off unless asked for
    debug = os.environ.get('FLASK_DEBUG') == '1'
    app.run(debug=debug, host=os.environ.get('HOST', '127.0.0.1'), port=port)
