import * as Notifications from 'expo-notifications';
import { DarkTheme, DefaultTheme, router, ThemeProvider } from 'expo-router';
import * as SplashScreen from 'expo-splash-screen';
import { useEffect } from 'react';
import { Platform, useColorScheme } from 'react-native';

import AppTabs from '@/components/app-tabs';
import LoginScreen from '@/components/login-screen';
import { AuthProvider, useAuth } from '@/lib/auth';
import { registerForPush } from '@/lib/push';

SplashScreen.preventAutoHideAsync();

function Gate() {
  const { token, ready } = useAuth();

  useEffect(() => {
    if (ready) SplashScreen.hideAsync();
  }, [ready]);

  // Register this device for push every time we have a session.
  useEffect(() => {
    if (token) void registerForPush(token);
  }, [token]);

  // Tapping a signal notification opens the signal inbox.
  useEffect(() => {
    if (!token || Platform.OS === 'web') return;
    const openFrom = (response: Notifications.NotificationResponse | null) => {
      const data = response?.notification.request.content.data as { type?: string } | undefined;
      if (data?.type === 'signal') router.navigate('/signals');
    };
    openFrom(Notifications.getLastNotificationResponse());
    const subscription = Notifications.addNotificationResponseReceivedListener(openFrom);
    return () => subscription.remove();
  }, [token]);

  if (!ready) return null;
  return token ? <AppTabs /> : <LoginScreen />;
}

export default function RootLayout() {
  const colorScheme = useColorScheme();
  return (
    <ThemeProvider value={colorScheme === 'dark' ? DarkTheme : DefaultTheme}>
      <AuthProvider>
        <Gate />
      </AuthProvider>
    </ThemeProvider>
  );
}
