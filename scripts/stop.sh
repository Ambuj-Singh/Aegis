#!/usr/bin/env bash

echo "Stopping Aegis..."

pkill -f "python.*main.py" || true

echo "Stopped."

