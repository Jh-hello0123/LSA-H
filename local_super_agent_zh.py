#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""中文版入口：固定中文语言包，全部逻辑在 agent_core.py。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agent_core

agent_core.set_lang("zh")
agent_core.main()
