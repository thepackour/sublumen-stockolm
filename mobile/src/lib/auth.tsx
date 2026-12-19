import { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';

import { api, setUnauthorizedHandler } from './api';
import { clearToken, loadToken, saveToken } from './token-store';

type AuthState = {
  token: string | null;
  ready: boolean;
  signIn: (email: string, password: string, otp?: string) => Promise<void>;
  signOut: () => Promise<void>;
};

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [token, setToken] = useState<string | null>(null);
  const [ready, setReady] = useState(false);

  const signOut = useCallback(async () => {
    setToken(null);
    await clearToken();
  }, []);

  useEffect(() => {
    loadToken()
      .then(setToken)
      .finally(() => setReady(true));
  }, []);

  useEffect(() => {
    setUnauthorizedHandler(() => void signOut());
    return () => setUnauthorizedHandler(null);
  }, [signOut]);

  const signIn = useCallback(async (email: string, password: string, otp?: string) => {
    const result = await api.login(email, password, otp);
    await saveToken(result.access_token);
    setToken(result.access_token);
  }, []);

  const value = useMemo(() => ({ token, ready, signIn, signOut }), [token, ready, signIn, signOut]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const value = useContext(AuthContext);
  if (!value) throw new Error('useAuth must be used inside AuthProvider');
  return value;
}

/** For screens rendered only after login. */
export function useToken(): string {
  const { token } = useAuth();
  if (!token) throw new Error('not signed in');
  return token;
}
