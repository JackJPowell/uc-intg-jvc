#!/bin/bash
set -e
cd /app
exec python3 -u intg-jvc/driver.py
