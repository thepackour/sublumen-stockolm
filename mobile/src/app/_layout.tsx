import * as Notifications from 'expo-notifications';
import { DarkTheme, router, ThemeProvider, type Theme } from 'expo-router';
import * as SplashScreen from 'expo-splash-screen';
import { useEffect } from 'react';
import { StatusBar } from 'expo-status-bar';
import { Platform } from 'react-native';

import AppTabs from '@/components/app-tabs';
import LoginScreen from '@/components/login-screen';
import { Colors } from '@/constants/theme';
import { AuthProvider, useAuth } from '@/lib/auth';
import { registerForPush } from '@/lib/push';

SplashScreen.preventAutoHideAsync();

// Navigation colors follow the app palette (dark only).
const navTheme: Theme = {
  ...DarkTheme,
  colors: {
    ...DarkTheme.colors,
    primary: Colors.dark.accent,
    background: Colors.dark.background,
    card: Colors.dark.background,
    text: Colors.dark.text,
    border: Colors.dark.border,
    notification: Colors.dark.accent,
  },
};

function Gate() {
  const { token, ready } = useAuth();

  useEffect(() => {
    if (ready) SplashScreen.hideAsync();
  }, [ready]);

  // Register this device for push every time we have a session.
  useEffect(() => {
    if (token) void registerForPush(token);
  }, [token]);

  // Tapping a notification opens the matching screen.
  useEffect(() => {
    if (!token || Platform.OS === 'web') return;
    const openFrom = (response: Notifications.NotificationResponse | null) => {
      const data = response?.notification.request.content.data as
        | { type?: string; analysis_id?: number; idea_id?: number }
        | undefined;
      if (data?.type === 'signal' || data?.type === 'hub') router.navigate('/signals');
      if (data?.type === 'order' || data?.type === 'weekly_report') router.navigate('/orders');
      if (data?.type === 'reconciliation') router.navigate('/');
      if (data?.type === 'strategy_idea') {
        router.navigate({ pathname: '/', params: { ideaId: String(data.idea_id) } });
      }
      if (data?.type === 'analysis' && data.analysis_id) {
        router.navigate({ pathname: '/analysis', params: { analysisId: String(data.analysis_id) } });
      }
    };
    openFrom(Notifications.getLastNotificationResponse());
    const subscription = Notifications.addNotificationResponseReceivedListener(openFrom);
    return () => subscription.remove();
  }, [token]);

  if (!ready) return null;
  return token ? <AppTabs /> : <LoginScreen />;
}

export default function RootLayout() {
  return (
    <ThemeProvider value={navTheme}>
      <StatusBar style="light" />
      <AuthProvider>
        <Gate />
      </AuthProvider>
    </ThemeProvider>
  );
}
