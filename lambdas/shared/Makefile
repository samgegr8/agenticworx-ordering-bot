build-SharedLayer:
	pip install -r requirements.txt -t $(ARTIFACTS_DIR)/python
	mkdir -p $(ARTIFACTS_DIR)/python/shared
	cp *.py $(ARTIFACTS_DIR)/python/shared/
	cd $(ARTIFACTS_DIR)/../../.. && cp -r prompts $(ARTIFACTS_DIR)/prompts
