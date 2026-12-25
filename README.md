# NewTab

A modern, customizable homepage manager with flip-card navigation and dynamic page management.

![NewTab Screenshot](https://img.shields.io/badge/Flask-Python-blue) ![Docker](https://img.shields.io/badge/Docker-Ready-green)

## Features

- 🎴 **Modern Flip Cards** - Premium glassmorphism interface with integrated tool labels
- 📑 **Dynamic Pages** - Create custom pages, assign cards to several of them, and give every page its own card order
- 🔍 **Unified Search** - Sleek, single-pill search bar for a cleaner aesthetic
- 🎨 **Customizable Cards** - Set images, colors, ready-made looks and multiple links per card, and hide the parts you do not need
- 🖱️ **Drag and Drop** - Move cards, pages and links by dragging, or with the arrow keys
- 📱 **Centered Responsive Layout** - Advanced CSS Grid with centered flex balancing for perfectly aligned rows
- 🟢 **Service Status** - Every link is checked on its own. The dot on the card is green when all links answer, yellow with a number when some do not, and red when none does; the back shows which ones (checked by the server, so in Docker `localhost` means the container)
- ⚡ **Smart Pagination** - Smooth link pagination for cards with many URLs

## Included Presets

The application comes with over 60 built-in presets for popular DevOps and IT tools, including:

**Cloud & Infrastructure:** AWS, Azure, Google Cloud, DigitalOcean, Kubernetes, OpenShift, Docker, Terraform, VMware, Nutanix, Dell, Windows, Red Hat

**DevOps & CI/CD:** Jenkins, GitLab, GitHub, Azure DevOps, ArgoCD, Nexus, Kasten, Veeam

**Databases & Storage:** PostgreSQL, MongoDB, MySQL, Redis, Elasticsearch, MinIO S3, NetApp

**Monitoring & Logging:** Grafana, Prometheus, Splunk, Uptime Kuma, LiveNX, Tufin, Monitor

**Security & Networking:** Cisco, Cisco ISE, Check Point, Palo Alto, CyberArk, Cybereason, McAfee, Trellix, Prisma Cloud, HAProxy, Nginx, Apache, Traefik, phpIPAM

**Productivity & Tools:** Outlook, Exchange, SharePoint, Wiki.js, Jira, Confluence, Swagger, Postman, Home Assistant, WordPress, Keycloak, ADFS, OmniSSA Horizon, Stratodesk, Chrome, Docs, ServiceNow

## Quick Start

### Using Docker Compose

```bash
docker compose up -d --build
```

The app will be available at `http://localhost:8200`

### Using Docker

```bash
docker build -t newtab .
docker run -d --name newtab -p 8200:5000 -v "$(pwd)/data:/app/data" newtab
```

Without the `-v` option, all cards are lost when the container is removed.

### Updating

Cards, settings and images are stored in the `data` folder, not in the image, so an update keeps them. Make a copy of
the folder first, just in case:

```bash
cp -a data data-backup
git pull
docker compose up -d --build
```

## Configuration

### Environment Variables

| Variable | Description | Default |
|----------|-------------|---------|
| `ADMIN_PASSWORD` | Password for `/admin` and `/api`. When empty, anyone who can reach the site can edit it | empty |
| `ADMIN_USERNAME` | User name for the admin login | `admin` |
| `DATA_DIR` | Folder that holds the database and uploads | `data` |
| `HOST` | Address for `python app.py`. Use `0.0.0.0` to allow other computers | `127.0.0.1` |
| `PORT` | Port for `python app.py` | `8585` |
| `FLASK_DEBUG` | Set to `1` for debug mode with `python app.py`. Never use it on a public server | off |

Set `ADMIN_PASSWORD` on any server that other people can reach, and serve it over HTTPS.

### Data Persistence

The application uses a single volume mount for user data persistence:

- `./data:/app/data`

The `data` directory is structured as follows:
- `data/database/data.json` - Stores cards, pages, and settings
- `data/database/data.json.bak` - The data from before the last save, used if `data.json` is damaged
- `data/uploads/` - Stores uploaded card images

### System Presets

System presets are stored in `config/presets.json`. Code changes to presets are built into the image, but you can override them by mounting a local config directory if needed:
- `./config:/app/config`

## Admin Panel

Access the admin panel at `/admin` to:
- Add, edit, copy and delete cards. The editor has one tab for the name, links and logo, and one for the look
- Apply only the look details you changed to all cards, after a confirmation that lists them
- Change the order of the cards: choose a page, then drag. Other pages keep their own order
- Add, rename, reorder and delete pages
- Configure the search bar, layout, footer and service status dots
- Download a backup and restore it (uploaded images are not included)

## Development

```bash
# Install dependencies
pip install -r requirements.txt

# Run locally at http://localhost:8585
python app.py

# Run the tests
python -m unittest discover tests
```

## License

MIT License
