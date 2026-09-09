#!/bin/bash

python -m alembic upgrade head

exec "$@"