.PHONY: install dev api web build serve test types

install:          ## install Python and web dependencies
	uv sync
	cd web && npm install

dev:              ## run FastAPI (:8765, auto-reload) and Vite (:5173) together; Ctrl-C stops both
	@trap 'kill 0' INT TERM EXIT; \
	uv run clipper serve --reload & \
	(cd web && npm run dev) & \
	wait

api:
	uv run clipper serve --reload

web:
	cd web && npm run dev

build:            ## build the frontend into web/dist (served by `clipper serve`)
	cd web && npm run build

serve: build      ## production: one server on http://127.0.0.1:8765
	uv run clipper serve

test:
	uv run pytest -q

types:            ## regenerate web/src/api/schema.ts from the FastAPI OpenAPI schema
	uv run python -c "import json; from clipper.server import app; print(json.dumps(app.openapi(), indent=1))" > web/openapi.json
	cd web && npm run types
