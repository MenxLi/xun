.PHONY: build-web build-docker test test-ext doc doc-build doc-dist doc-clean doc-update doc-sync

DOC_PATH := src/xun/assets/docs

web/public/icon-512.png: scripts/build_icons.py web/public/icon.svg
	uv run python scripts/build_icons.py

build-web: web/public/icon-512.png
	cd web && npm i && npm run build

build-docker: build-web
	docker build -t xun -f docker/Dockerfile .

doc:
	xunc . \
		--env "XUN_AUTO_CONFIRM=true,XUN_ENABLE_EXTENSIONS=false" \
		--exec "xun --non-interactive '请按照docs/AGENTS.md的要求制作文档'" \
		--name "xun-doc" \
		--port ""

doc-update:
	xunc . \
		--env "XUN_AUTO_CONFIRM=true" \
		--exec "xun --non-interactive \
			'请按照docs/AGENTS.md的要求，查看源码最近的变动，按照最近更新内容更新文档并优化目前的文档内容，保持整体文档简明扼要，如发现之前的错误，请及时修正'" \
		--name "xun-doc" \
		--port ""

doc-build:
	cd docs && npm i && npm run docs:build

doc-dist:
	@if [ ! -f "site/index.html" ]; then \
		echo "Documentation not generated; skipping distribution."; \
	else \
		echo "Copying generated documentation to $(DOC_PATH)/"; \
		if [ ! -d "$(DOC_PATH)" ]; then \
			mkdir -p $(DOC_PATH); \
		fi; \
		rm -rf $(DOC_PATH)/*; \
		cp -r site/* $(DOC_PATH)/; \
	fi

doc-clean:
	if [ -d "site" ]; then \
		rm -rf site; \
	fi \
	&& rm -rf docs/ && git checkout -- docs/

# Synchronize the packaged documentation with the one shipped in the PyPI xun-agent wheel.
# Useful when installing from source without generating the docs locally.
doc-sync:
	sh scripts/sync_docs.sh $(DOC_PATH)

test:
	uv run python -m unittest discover -s test -t . -v

test-ext:
	uv run python -m unittest test.test_extensions \
		extensions.mcp.test_mcp_extension \
		extensions.skills.test_skills \
		extensions.stat.test_stat -v