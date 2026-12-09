PYTHON ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)

.PHONY: check verify-sites-archive
check:
	npm --prefix sites test
	$(PYTHON) -m unittest discover -s tests -v

verify-sites-archive:
	$(PYTHON) scripts/check_sites_archive.py "$(ARCHIVE)"
