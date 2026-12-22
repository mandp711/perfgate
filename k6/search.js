// Default load profile: 50 virtual users hitting /search for 30s.
// perfgate sets BASE_URL to point at the main or PR container.
import http from 'k6/http';
import { check } from 'k6';

const BASE_URL = __ENV.BASE_URL || 'http://localhost:8080';
const QUERIES = ['shoes', 'laptop', 'coffee', 'desk lamp', 'headphones', 'backpack'];

export const options = {
  vus: Number(__ENV.VUS || 50),
  duration: __ENV.DURATION || '30s',
};

export default function () {
  const q = QUERIES[Math.floor(Math.random() * QUERIES.length)];
  const res = http.get(`${BASE_URL}/search?q=${encodeURIComponent(q)}`);
  check(res, { 'status is 200': (r) => r.status === 200 });
}
