/* Copyright (c) 2026 Caldrexa Inc. All rights reserved. Proprietary and confidential. Unauthorized copying or distribution is strictly prohibited. */
const http = require('http');

http.get('http://localhost:3000/api/parse-gpkg?url=http://example.com/test.gpkg', (res) => {
  let data = '';
  res.on('data', chunk => data += chunk);
  res.on('end', () => console.log('Response:', data));
}).on('error', err => console.log('Error:', err.message));
