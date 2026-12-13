import crypto from 'node:crypto';

export const COOKIE_NAME = 'pca_session';
const PBKDF2_ITERATIONS = 240_000;
const SESSION_TTL_SEC = 12 * 3600;
const REMEMBER_TTL_SEC = 30 * 24 * 3600;

export type RoleId = 'admin' | 'reviewer' | 'viewer';

export interface PublicUser {
  username: string;
  display: string;
  role: RoleId;
  role_name: string;
  admin: boolean;
  disabled?: boolean;
  created?: string;
}

interface StoredUser {
  username: string;
  display: string;
  role: RoleId;
  salt: string;
  password_hash: string;
  disabled: boolean;
  created: string;
}

interface SessionEntry {
  username: string;
  expiresAt: number;
  remember: boolean;
}

const ROLE_NAMES: Record<RoleId, string> = {
  admin: '管理员',
  reviewer: '造价评审员',
  viewer: '只读访客',
};

export function hashPassword(password: string, saltHex: string): string {
  const salt = Buffer.from(saltHex, 'hex');
  return crypto.pbkdf2Sync(password, salt, PBKDF2_ITERATIONS, 32, 'sha256').toString('hex');
}

export function verifyPassword(password: string, saltHex: string, expectedHashHex: string): boolean {
  if (!password || !saltHex || !expectedHashHex) return false;
  const computed = Buffer.from(hashPassword(password, saltHex), 'hex');
  const expected = Buffer.from(expectedHashHex, 'hex');
  if (computed.length !== expected.length) return false;
  return crypto.timingSafeEqual(computed, expected);
}

export function parseCookieToken(cookieHeader: string | undefined): string {
  if (!cookieHeader) return '';
  for (const part of cookieHeader.split(';')) {
    const idx = part.indexOf('=');
    if (idx === -1) continue;
    const key = part.slice(0, idx).trim();
    const val = part.slice(idx + 1).trim();
    if (key === COOKIE_NAME) {
      return decodeURIComponent(val);
    }
  }
  return '';
}

export function buildSessionCookie(token: string, remember: boolean, isHttps: boolean): string {
  const maxAge = remember ? REMEMBER_TTL_SEC : SESSION_TTL_SEC;
  const sameSite = isHttps ? 'SameSite=None; Secure' : 'SameSite=Lax';
  return `${COOKIE_NAME}=${encodeURIComponent(token)}; Max-Age=${maxAge}; Path=/; HttpOnly; ${sameSite}`;
}

export function clearSessionCookie(isHttps: boolean): string {
  const sameSite = isHttps ? 'SameSite=None; Secure' : 'SameSite=Lax';
  return `${COOKIE_NAME}=; Max-Age=0; Path=/; HttpOnly; ${sameSite}`;
}

export class UserStore {
  private users = new Map<string, StoredUser>();
  private sessions = new Map<string, SessionEntry>();

  constructor() {
    // Seed default admin account matching auth.py PBKDF2-HMAC-SHA256 hash for "admin123!@#"
    this.users.set('admin', {
      username: 'admin',
      display: 'admin',
      role: 'admin',
      salt: '0922e00ab72be9b46332545f6c27da53',
      password_hash: '736d120b9d7284aa4389432081dd4b1d731d70c0160f2d171c682e6ac465bf55',
      disabled: false,
      created: '2026-06-01 09:00:00',
    });
  }

  private toPublic(u: StoredUser): PublicUser {
    return {
      username: u.username,
      display: u.display || u.username,
      role: u.role,
      role_name: ROLE_NAMES[u.role] || '造价评审员',
      admin: u.role === 'admin',
      disabled: u.disabled,
      created: u.created,
    };
  }

  login(usernameRaw: string, password: string, remember = false): { token: string; user: PublicUser } {
    const username = String(usernameRaw || '').trim();
    const user = this.users.get(username);
    if (!user || user.disabled || !verifyPassword(password, user.salt, user.password_hash)) {
      throw new Error('用户名或密码不正确');
    }
    const token = crypto.randomBytes(24).toString('hex');
    const ttlMs = (remember ? REMEMBER_TTL_SEC : SESSION_TTL_SEC) * 1000;
    this.sessions.set(token, {
      username: user.username,
      expiresAt: Date.now() + ttlMs,
      remember,
    });
    return { token, user: this.toPublic(user) };
  }

  current(token: string): PublicUser | null {
    if (!token) return null;
    const sess = this.sessions.get(token);
    if (!sess) return null;
    if (Date.now() > sess.expiresAt) {
      this.sessions.delete(token);
      return null;
    }
    const user = this.users.get(sess.username);
    if (!user || user.disabled) {
      this.sessions.delete(token);
      return null;
    }
    return this.toPublic(user);
  }

  logout(token: string): void {
    if (token) {
      this.sessions.delete(token);
    }
  }

  listUsers(): PublicUser[] {
    return Array.from(this.users.values()).map(u => this.toPublic(u));
  }

  createUser(usernameRaw: string, password: string, roleRaw = 'reviewer', displayRaw = ''): PublicUser {
    const username = String(usernameRaw || '').trim();
    if (!/^[a-zA-Z0-9_.-]{2,32}$/.test(username)) {
      throw new Error('用户名须为 2~32 位字母、数字、下划线或点号');
    }
    if (this.users.has(username)) {
      throw new Error('用户名已存在');
    }
    if (!password || password.length < 8) {
      throw new Error('密码长度至少 8 位');
    }
    const role: RoleId = roleRaw === 'admin' || roleRaw === 'viewer' ? roleRaw : 'reviewer';
    const salt = crypto.randomBytes(16).toString('hex');
    const now = new Date().toISOString().replace('T', ' ').slice(0, 19);
    const stored: StoredUser = {
      username,
      display: String(displayRaw || username).trim() || username,
      role,
      salt,
      password_hash: hashPassword(password, salt),
      disabled: false,
      created: now,
    };
    this.users.set(username, stored);
    return this.toPublic(stored);
  }

  changePassword(username: string, oldPassword: string, newPassword: string): void {
    const user = this.users.get(username);
    if (!user || !verifyPassword(oldPassword, user.salt, user.password_hash)) {
      throw new Error('当前密码不正确');
    }
    if (!newPassword || newPassword.length < 8) {
      throw new Error('新密码长度至少 8 位');
    }
    const salt = crypto.randomBytes(16).toString('hex');
    user.salt = salt;
    user.password_hash = hashPassword(newPassword, salt);
  }
}
