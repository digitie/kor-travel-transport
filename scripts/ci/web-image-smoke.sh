#!/usr/bin/env bash
# 웹 이미지를 만들어 네트워크 없이 띄워 본다. 사용: web-image-smoke.sh <frontend|transport-admin-web> <커밋>
# 이미지에 든 파일은 공용 check-web-image.cjs와 verify-web-runtime.cjs가 보고, 여기서는 첫 화면이 뜨는지 본다.
set -euo pipefail

role=${1:?역할}
revision=${2:?커밋}
case "$role" in
  frontend)
    app=frontend; release=RELEASE_SHA; port=3000; page=/; extra=(--public-web); env=() ;;
  transport-admin-web)
    app=packages/kor-travel-transport-admin/frontend; release=TRANSPORT_ADMIN_RELEASE_SHA; port=12305; page=/login
    extra=(--require public/maplibre)
    env=() ;;
  *) echo "모르는 역할: $role" >&2; exit 2 ;;
esac

image="smoke/$role:$revision"
name="smoke-$role-$$"
work=$(mktemp -d)
trap 'docker rm -f "$name" >/dev/null 2>&1 || true; rm -rf "$work"' EXIT

DOCKER_BUILDKIT=1 docker build --file "$app/Dockerfile" --build-arg "$release=$revision" --tag "$image" .
docker run --rm --network none "$image" node verify-web-runtime.cjs "$role" "$revision"
tar -xzf "$app"/vendor/kor-travel-ui-*.tgz -C "$work" package/check-web-image.cjs
docker run --rm -i --network none --workdir /app --entrypoint node "$image" - --server server.js "${extra[@]}" \
  <"$work/package/check-web-image.cjs"

if [ "$role" = transport-admin-web ]; then
  # 이 컨테이너에서만 쓰는 가짜 값이다.
  password=$(docker run --rm --network none --entrypoint node "$image" --input-type=module -e \
    'import { hashAdminPassword } from "@kor-travel/ui/admin-password"; console.log(await hashAdminPassword("ci-only-password-0000"))')
  env=(-e TRANSPORT_UI_USER=admin -e "TRANSPORT_UI_PASSWORD=$password"
    -e TRANSPORT_UI_SESSION_SECRET=ci-only-session-secret-0123456789abcdef
    -e TRANSPORT_ADMIN_WRITE_TOKEN=ci-only-write-token-0123456789abcdef
    -e TRANSPORT_UI_PUBLIC_ORIGIN=https://example.invalid -e TRANSPORT_API_INTERNAL_URL=http://127.0.0.1:12302)
fi
docker run -d --name "$name" --network none "${env[@]}" "$image" >/dev/null
for _ in $(seq 30); do
  if docker exec "$name" curl -fsS --max-time 4 -o /tmp/page.html "http://127.0.0.1:$port$page"; then
    # 스타일과 스크립트가 이미지 안에서 실제로 나오는지 본다.
    docker exec "$name" sh -c '
      set -e
      grep -q "<html" /tmp/page.html
      for type in css js; do
        file=$(grep -o "/_next/static/[^\"\\\\ ]*\.$type" /tmp/page.html | head -1)
        test -n "$file"
        curl -fsS --max-time 4 -o /dev/null "http://127.0.0.1:'"$port"'$file"
      done'
    echo "PASS $role $page"
    exit 0
  fi
  sleep 1
done
docker logs "$name" 2>&1 | tail -40 >&2
echo "FAIL $role: 첫 화면이 뜨지 않음" >&2
exit 1
