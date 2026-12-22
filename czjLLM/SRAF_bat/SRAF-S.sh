#!/bin/bash

export GLM_UI_MODE=central
export GLM_WEB_REMOTE=lan
export GLM_WEB_HOST=192.168.0.134
export GLM_WEB_PORT=9010
export GLM_CENTRAL_HISTORY=off

cd /mntCZJ/TopicClassification/GenerativeLanguageModel
python -m czjLLM.czjLLM_TextProcessing --config yaml/es_config.yaml
