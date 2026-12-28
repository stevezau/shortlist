#!/bin/bash
# Usage: ci_boot_image.sh IMAGE NAME. Starts IMAGE as container NAME and waits for it to report healthy.
set -euo pipefail

image="$1"
name="$2"

# A named volume, not a bind mount: /config must be writable by the dropped-to UID, and a bind mount would be
# root-owned and mask exactly the permission bug this exists to catch. 99/100 is the Unraid template's default: not
# the entrypoint's fallback of 1000, and group 100 already exists in the base image.
docker run -d --name "$name" -e PUID=99 -e PGID=100 -p 5959:5959 -v "shortlist-$name:/config" "$image"

# The image's HEALTHCHECK runs every 30s after a 20s start period, so two minutes covers several attempts.
for _ in $(seq 1 60); do
    state=$(docker inspect "$name" --format '{{.State.Health.Status}}' 2>/dev/null || echo gone)
    if [[ "$state" == healthy ]]; then
        echo "healthy"
        # As the dropped-to user, and through the app's own path: without the docs, Ask Shortlist can't answer how-to
        # questions, and nothing else would notice.
        docker exec -u 99:100 "$name" python -c "from shortlist.server.assistant import docs; assert docs.parts()"
        exit 0
    fi
    [[ "$state" != gone ]] || break
    sleep 2
done

echo "::error::the image never reported healthy"
docker inspect "$name" --format 'state={{.State.Status}} exit={{.State.ExitCode}}' || true
docker logs "$name" 2>&1 | tail -50
exit 1
