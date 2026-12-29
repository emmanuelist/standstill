#!/usr/bin/env bash
# What the command says when it cannot search: always a reason, and status 2, which never means a race.
set -uo pipefail
cd "$(dirname "$0")/.."
folder=$(mktemp -d); failed=0
c() { gcc -O2 -pthread -o "$folder/$1" -x c - "${@:2}"; }
refused() {
    local reason=$1 said status; shift
    said=$(python3 -m standstill "$@" 2>&1); status=$?
    if [ $status = 2 ] && grep -q -- "$reason" <<<"$said"; then echo "PASS $reason"; else
        echo "FAIL $reason: status $status"; echo "$said"; failed=1; fi
}
c still <<<'#include <unistd.h>
int main(void) { for (;;) pause(); }'
c broken <<<'int main(void) { return 3; }'
c static -static <<<'int main(void) { return 0; }'
gcc -shared -fPIC -o "$folder/libnothere.so" -x c - <<<'int there(void) { return 0; }'
c needs -L"$folder" -lnothere -Wl,--no-as-needed <<<'int there(void); int main(void) { return there(); }'
echo '{}' >"$folder/empty.json"

refused 'No such file' find "$folder/none"
refused 'not a program for Linux' find README.md
refused 'linked statically' find "$folder/static"
refused 'is not a file' find --file "$folder/none" "$folder/broken"
refused 'is not what `find` writes' replay "$folder/empty.json"
refused 'without a hold too often to tell what a hold does: it did not end in 1 s' find --within 1 "$folder/still"
refused 'without a hold too often to tell what a hold does: it ended with status 3' find "$folder/broken"
refused 'did not get as far as its main .*libnothere.so' find "$folder/needs"
exit $failed
