all:

clean:
	find . -not -path '*/.git/*' \
		\( -name '*,cover' -o -name __pycache__ \) -prune \
		-exec rm -rf '{}' ';'
	rm -rf .mypy_cache .pytest_cache .ruff_cache
	rm -f .coverage

check: test

lint:
	ruff check
	ty check
	pyrefly check
	zuban check
	mypy .
	basedpyright

test:
	uv run pytest --ignore=tests/live

livetest:
	uv run pytest tests/live

syncmaps:
	uv run -m scripts.sync_maps

.PHONY: all clean check lint livetest syncmaps test
