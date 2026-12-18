# Running the checks

Run commands from the repository root unless noted. Use only disposable local data. No payment, mail, storage, or image service credentials are required. The commands below use PowerShell.

## Python

```powershell
uv sync --project apps/api --locked --extra dev --python 3.12
uv run --project apps/api --locked --extra dev ruff check apps/api/app apps/api/alembic tests scripts
uv run --project apps/api --locked --extra dev python -m pytest -c apps/api/pyproject.toml tests --ignore=tests/integration -rs
```

The database concurrency and migration tests skip without a dedicated PostgreSQL URL. To include them, run the following block with Docker available. It starts a fresh PostgreSQL instance in memory and binds a random port on loopback. The tests create and drop individual schemas. The block removes the container it created.

```powershell
$env:POSTGRES_PASSWORD = [Guid]::NewGuid().ToString('N')
$id = docker run -d --rm -p 127.0.0.1::5432 --tmpfs /var/lib/postgresql/data -e POSTGRES_PASSWORD -e POSTGRES_DB=gdp_test postgres:16-alpine
if ($LASTEXITCODE -ne 0) { throw 'Could not start PostgreSQL' }
try {
    $port = (docker port $id 5432/tcp).Split(':')[-1]
    $env:TEST_POSTGRES_URL = "postgresql+psycopg://postgres:$($env:POSTGRES_PASSWORD)@127.0.0.1:$port/gdp_test"
    for ($i = 0; $i -lt 60; $i++) {
        docker exec $id pg_isready -h 127.0.0.1 -U postgres -d gdp_test -q
        if ($LASTEXITCODE -eq 0) { break }
        Start-Sleep -Seconds 1
    }
    if ($LASTEXITCODE -ne 0) { throw 'PostgreSQL did not start' }
    uv run --project apps/api --locked --extra dev python -m pytest -c apps/api/pyproject.toml tests --ignore=tests/integration -rs
} finally {
    Remove-Item Env:\TEST_POSTGRES_URL, Env:\POSTGRES_PASSWORD -ErrorAction SilentlyContinue
    docker stop $id
}
```

Use a separate shell with no existing test settings. The isolated worker test stops its own Celery processes and clears its own Redis database.

```powershell
$project = "portrait-" + [Guid]::NewGuid().ToString('N')
$compose = "tests/integration/compose.preview-recovery.yml"
try {
    docker compose -p $project -f $compose up --build --exit-code-from test --abort-on-container-exit
} finally {
    docker compose -p $project -f $compose down -v
}
```

## Browser and client

Use Chrome and the Playwright browser binaries. The browser installation command downloads Chromium, Firefox, and WebKit. A separate Chrome installation is required for the branded desktop profile and unit tests.

```powershell
Set-Location apps/web
npm ci --ignore-scripts --no-audit --no-fund
npx playwright install chromium firefox webkit
npm run build -- --configuration production
node node_modules/typescript/bin/tsc -p tsconfig.e2e.json --noEmit
node node_modules/typescript/bin/tsc -p tsconfig.spec.json --noEmit
npm test -- --browsers=ChromeHeadless
npm run e2e:mock
npm run e2e:release
```

The mock suite intercepts API calls and runs headlessly on ten browser profiles. The mobile and tablet profiles use emulation. WebKit coverage does not establish physical Safari behavior. The release suite serves a temporary migrated application, checks the studio, simulates checkout, and verifies that the image processing steps produced real files. Add `-- --headed` to the release command to watch Chromium.

The nginx header check requires a local nginx instance. For complete coverage run the following block **instead of** the default mock command, from `apps/web` after the build.

```powershell
$site = (Resolve-Path dist/dog-portrait-web/browser).Path
$config = (Resolve-Path nginx.conf).Path
$id = docker run -d --rm -p 127.0.0.1::80 --mount "type=bind,src=$site,dst=/usr/share/nginx/html,readonly" --mount "type=bind,src=$config,dst=/etc/nginx/conf.d/default.conf,readonly" nginx:alpine
if ($LASTEXITCODE -ne 0) { throw 'Could not start nginx' }
try {
    $port = (docker port $id 80/tcp).Split(':')[-1]
    $env:E2E_BASE_URL = "http://127.0.0.1:$port"
    $env:E2E_MANAGE_SERVERS = '0'
    $env:E2E_NGINX = '1'
    npm run e2e:mock
} finally {
    Remove-Item Env:\E2E_BASE_URL, Env:\E2E_MANAGE_SERVERS, Env:\E2E_NGINX -ErrorAction SilentlyContinue
    docker stop $id
}
```

## Local security checks

With Gitleaks and Bandit installed, run these checks from the root. Keep reports and browser traces out of Git. Compare the two lockfiles against current public advisories locally before distributing a new snapshot.

```powershell
gitleaks git . --redact=100 --no-banner
gitleaks dir . --redact=100 --no-banner
bandit -r apps/api/app scripts -ll
git fsck --full
```

The checks cover simulated service responses. They do not establish real model quality, external provider behavior, or production deployment security.
