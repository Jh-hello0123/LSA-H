#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""English entry: fixes the English language pack; all logic lives in agent_core.py."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agent_core

agent_core.set_lang("en")
agent_core.main()
