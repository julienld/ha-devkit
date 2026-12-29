# Compose runs this inside a disposable, read-only Core image.
set -eu
set -- /wheels/ha_devkit-*.whl
test "$#" -eq 1 || { echo "Build exactly one wheel in dist/"; exit 1; }
python -m zipfile -e "$1" /tmp/site
export PYTHONPATH=/tmp/site
mkdir /tmp/examples
for name in devkit_demo devkit_assist; do
    if test -f "/wheels/$name.zip"; then
        python -m zipfile -e "/wheels/$name.zip" /tmp/examples
    else
        cp -R "/templates/$name" "/tmp/examples/$name"
        python -m ha_devkit vendor "/tmp/examples/$name"
    fi
    python -m ha_devkit vendor "/tmp/examples/$name" --check
done
# Only this fixture announces a future protocol. The shipped wheel stays intact.
cp -R /tmp/site /tmp/compat
sed -i 's/0\.3\.0"/0.3.0+compat.b"/; s/^PROTOCOL_VERSION = 1$/PROTOCOL_VERSION = 2/' /tmp/compat/ha_devkit/_version.py
mkdir /tmp/compat_target
cp /tmp/examples/devkit_demo/manifest.json /tmp/compat_target/
PYTHONPATH=/tmp/compat python -m ha_devkit vendor /tmp/compat_target
PYTHONPATH=/tmp/compat python -m ha_devkit vendor /tmp/compat_target --check
# Only the collision tests get an unrelated global installation.
unset PYTHONPATH
DEVKIT_DEMO_DEV=0 python -m unittest discover -s /lab -p test_core.py -v
python -m unittest discover -s /lab -p test_core.py -v
if test -f /wheels/previous.zip; then
    python -m zipfile -e /wheels/previous.zip /tmp/previous
fi
for order in ab ba; do
    PYTHONPATH=/tmp/site DEVKIT_ORDER="$order" python -m unittest discover -s /lab -p test_coexistence.py -v
    if test -d /tmp/previous; then
        DEVKIT_PREVIOUS=1 PYTHONPATH=/tmp/site DEVKIT_ORDER="$order" python -m unittest discover -s /lab -p test_coexistence.py -v
    fi
done
DEVKIT_DEMO_DEV=0 python -m unittest discover -s /lab -p test_assist.py -v
DEVKIT_TEST_ADMIN=1 python -m unittest discover -s /lab -p test_assist.py -v
python -m unittest discover -s /lab -p test_assist.py -v
if test -f /wheels/ha_mcp_tools.zip; then
    echo '7709285a28d7bd25ca8e1cc55403fc60b855c18dae003d23eec9da8013a83646  /wheels/ha_mcp_tools.zip' | sha256sum -c -
    python -m unittest discover -s /lab -p test_mcp_bridge.py -v
fi
