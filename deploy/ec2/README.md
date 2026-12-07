# Deploy VN Music Radar to the app EC2 instance

This setup serves the Vite frontend and FastAPI through Nginx on port 80. The API and daily collector run as separate systemd services. The API listens only on `127.0.0.1:8000`; Nginx is the only public web listener.

The Neo4j host uses [neo4j-compose.yml](neo4j-compose.yml), with Bolt bound to the DB instance's private IPv4 and the Browser bound to localhost. Its Docker volume stores database files across container replacement.

## AWS network rules

On the app instance security group, allow:

- TCP 22 from your current public IP for SSH.
- TCP 80 from the audience that should use the site (use `0.0.0.0/0` only for a public site).

On the Neo4j instance security group, allow TCP 7687 from the **app instance security group**. Set `NEO4J_URI` to `neo4j://<NEO4J_PRIVATE_IP>:7687`. Do not open Neo4j or the API's port 8000 to the public Internet.

## Install Neo4j on the DB instance

Copy `deploy/ec2/neo4j-compose.yml`, `deploy/ec2/neo4j.env.example`, and `deploy/ec2/install_neo4j_host.sh` to `/opt/vn-music-radar-db` on the DB EC2 instance. Copy the example to `.env`, set `NEO4J_PASSWORD`, and keep `.env` root-only, then run:

```bash
sudo bash /opt/vn-music-radar-db/install_neo4j_host.sh
```

The database host only exposes Bolt on its private IP. Neo4j Browser is available through an SSH tunnel to localhost port 7474.

To seed a fresh database, transfer `data/interim/graph/`, `data/interim/documents.csv`, and `data/processed/web/graph_clean/` to the app host, then run `uv run python main.py neo4j load` there with the app `.env` pointing to the DB private IP. The loader refuses to overwrite a graph that already has entities.

## Deploy

From the repository root, build and upload a release using the EC2 key pair that launched the app instance:

```bash
bash scripts/deploy_ec2.sh ubuntu@3.107.55.252 /path/to/your-ec2-key.pem
```

The release contains the code, seeds, analysis CSVs used by the web app, and the built frontend. It excludes `.env`, raw crawl data, local Python environments, and Node modules. The script installs Python dependencies and Chromium on the EC2 host.

If you have prepared a production environment file (with the Neo4j address reachable from EC2), pass it separately so secrets are transferred over SSH and never enter the release archive:

```bash
VN_MUSIC_ENV_FILE=/path/to/app.env bash scripts/deploy_ec2.sh ubuntu@3.107.55.252 /path/to/your-ec2-key.pem
```

The first deploy creates `/etc/vn-music-radar/app.env` from `.env.example` and stops before starting services. Edit that file on the instance, at minimum setting `NEO4J_URI`, `NEO4J_USER`, and `NEO4J_PASSWORD`. Add `YOUTUBE_API_KEY`, `SPOTIFY_CLIENT_ID`, `SPOTIFY_CLIENT_SECRET`, and `OPENROUTER_API_KEY` as needed for configured sources and LLM verification. Then run:

```bash
sudo bash /opt/vn-music-radar/deploy/ec2/install.sh
```

Set `ASK_ANSWER_BACKEND=evidence` to show retrieved quotes directly. Set `ASK_ANSWER_BACKEND=openrouter` to send the question and quotes selected by GraphRAG to OpenRouter for answer composition. It uses `OPENROUTER_API_KEY` and `OPENROUTER_MODEL` by default. `ASK_OPENROUTER_API_KEY` and `ASK_OPENROUTER_MODEL` can override just the question answering service. Vector search separately requires an embedding service, an online Neo4j vector index, and indexed evidence embeddings. In OpenRouter mode, Vector displays retrieved quotes directly.

The scheduler immediately runs its bootstrap crawl, retries an incomplete bootstrap, then runs every day at 07:00 Vietnam time. Service logs are available with:

```bash
sudo journalctl -u vn-music-radar-api -u vn-music-radar-scheduler -f
```

Check the web/API health at `http://<app-public-ip>/api/health`. The app instance currently has an auto-assigned public IP; attach an Elastic IP before relying on a fixed public address or DNS record.
