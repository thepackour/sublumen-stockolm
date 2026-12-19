import * as Device from 'expo-device';
import * as Notifications from 'expo-notifications';
import { AndroidImportance } from 'expo-notifications';
import { Platform } from 'react-native';

import { api } from './api';
import { EAS_PROJECT_ID } from './config';

// Show notifications while the app is open, too.
if (Platform.OS !== 'web') {
  Notifications.setNotificationHandler({
    handleNotification: async () => ({
      shouldShowBanner: true,
      shouldShowList: true,
      shouldPlaySound: true,
      shouldSetBadge: false,
    }),
  });
}

export type PushSetupResult =
  | { ok: true; token: string }
  | { ok: false; reason: string };

/**
 * Ask for permission, get this device's Expo push token and register it with
 * the server. Safe to call on every launch: the server upserts by token.
 */
export async function registerForPush(accessToken: string): Promise<PushSetupResult> {
  if (Platform.OS === 'web') return { ok: false, reason: '웹에서는 푸시 알림을 받을 수 없습니다.' };
  if (!Device.isDevice) return { ok: false, reason: '푸시 알림은 실제 기기에서만 받을 수 있습니다.' };

  if (Platform.OS === 'android') {
    // Must match channel_id the server sends ("signals").
    await Notifications.setNotificationChannelAsync('signals', {
      name: '매매 신호',
      importance: AndroidImportance.HIGH,
      sound: 'default',
    });
  }

  const current = await Notifications.getPermissionsAsync();
  let granted = current.granted;
  if (!granted) {
    granted = (await Notifications.requestPermissionsAsync()).granted;
  }
  if (!granted) return { ok: false, reason: '알림 권한이 꺼져 있습니다. 설정에서 켜 주세요.' };

  if (!EAS_PROJECT_ID) {
    return { ok: false, reason: 'EAS 프로젝트 ID가 없습니다. mobile 폴더에서 `npx eas-cli init`을 실행해 주세요.' };
  }

  try {
    const { data } = await Notifications.getExpoPushTokenAsync({ projectId: EAS_PROJECT_ID });
    await api.registerDevice(accessToken, data, Platform.OS, Device.deviceName ?? undefined);
    return { ok: true, token: data };
  } catch (error) {
    return { ok: false, reason: error instanceof Error ? error.message : String(error) };
  }
}
