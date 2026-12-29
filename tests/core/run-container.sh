# Compose runs this inside a disposable, read-only Core image.
set -eu
set -- /wheels/ha_devkit-*.whl
test "$#" -eq 1 || { echo "Build exactly one wheel in dist/"; exit 1; }
python -m zipfile -e "$1" /tmp/site
export PYTHONPATH=/tmp/site
cp -R /templates /tmp/examples
for example in /tmp/examples/devkit_demo /tmp/examples/devkit_assist; do
    python -m ha_devkit vendor "$example"
    python -m ha_devkit vendor "$example" --check
done
# Only this fixture announces a future protocol. The shipped wheel stays intact.
cp -R /tmp/site /tmp/compat
sed -i 's/0\.2\.0"/0.2.0+compat.b"/; s/^PROTOCOL_VERSION = 1$/PROTOCOL_VERSION = 2/' /tmp/compat/ha_devkit/_version.py
mkdir /tmp/compat_target
cp /tmp/examples/devkit_demo/manifest.json /tmp/compat_target/
PYTHONPATH=/tmp/compat python -m ha_devkit vendor /tmp/compat_target
PYTHONPATH=/tmp/compat python -m ha_devkit vendor /tmp/compat_target --check
DEVKIT_DEMO_DEV=0 python -m unittest discover -s /lab -p test_core.py -v
python -m unittest discover -s /lab -p test_core.py -v
for order in ab ba; do
    DEVKIT_ORDER="$order" python -m unittest discover -s /lab -p test_coexistence.py -v
done
python -m unittest discover -s /lab -p test_assist.py -v
