PYTHON ?= python3

.PHONY: test

# Match the repository's Python 3.12 CI regression setup and suite.
test:
	$(PYTHON) -m pip install --disable-pip-version-check --requirement requirements-test-py312.txt
	cp video-streaming/video_streaming/.env.example video-streaming/video_streaming/.env
	cd video-streaming/scripts && sh generate_grpc_codes.sh
	PYTHONPATH=video-streaming $(PYTHON) -m unittest discover -s video-streaming/tests -v
