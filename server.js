import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const PORT = Number(process.env.PORT) || 3000;
const DOCS_DIR = path.join(__dirname, 'docs', '业务架构图');
const STATIC_DIR = path.join(__dirname, 'static');

const MIME_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.svg': 'image/svg+xml; charset=utf-8',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.gif': 'image/gif',
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.md': 'text/markdown; charset=utf-8',
  '.ico': 'image/x-icon',
};

function serveFile(res, filePath) {
  if (!fs.existsSync(filePath) || !fs.statSync(filePath).isFile()) {
    res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
    res.end('404 Not Found');
    return;
  }
  const ext = path.extname(filePath).toLowerCase();
  const contentType = MIME_TYPES[ext] || 'application/octet-stream';
  res.writeHead(200, { 'Content-Type': contentType });
  fs.createReadStream(filePath).pipe(res);
}

const server = http.createServer((req, res) => {
  const urlObj = new URL(req.url || '/', `http://${req.headers.host || 'localhost'}`);
  const pathname = decodeURIComponent(urlObj.pathname);

  if (pathname === '/api/health') {
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8' });
    res.end(JSON.stringify({ ok: true }));
    return;
  }

  // Default home page: show 图纸识别与提资-架构与业务流程-现代科技版.html (all previous versions preserved and linked in nav)
  if (pathname === '/' || pathname === '/index.html') {
    serveFile(res, path.join(DOCS_DIR, '图纸识别与提资-架构与业务流程-现代科技版.html'));
    return;
  }

  // Serve files under /docs/业务架构图/ or directly by filename
  const directDocCandidate = path.resolve(DOCS_DIR, pathname.replace(/^\/+/, ''));
  if (directDocCandidate.startsWith(DOCS_DIR) && fs.existsSync(directDocCandidate) && fs.statSync(directDocCandidate).isFile()) {
    serveFile(res, directDocCandidate);
    return;
  }

  // Serve /docs/... paths
  if (pathname.startsWith('/docs/')) {
    const docTarget = path.resolve(__dirname, pathname.replace(/^\/+/, ''));
    if (docTarget.startsWith(path.join(__dirname, 'docs'))) {
      serveFile(res, docTarget);
      return;
    }
  }

  // Serve /help/... or other files from /static
  const staticCandidate = path.resolve(STATIC_DIR, pathname.replace(/^\/+/, ''));
  if (staticCandidate.startsWith(STATIC_DIR) && fs.existsSync(staticCandidate) && fs.statSync(staticCandidate).isFile()) {
    serveFile(res, staticCandidate);
    return;
  }

  res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
  res.end('Not Found');
});

server.listen(PORT, '0.0.0.0', () => {
  console.log(`Architecture diagram viewer listening on http://0.0.0.0:${PORT}`);
});
