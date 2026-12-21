import { NativeTabs } from 'expo-router/native-tabs';

import { Colors } from '@/constants/theme';

const dashboard = require('@/assets/images/tabIcons/dashboard.png');
const signals = require('@/assets/images/tabIcons/signals.png');
const orders = require('@/assets/images/tabIcons/orders.png');
const analysis = require('@/assets/images/tabIcons/analysis.png');

export default function AppTabs() {
  const colors = Colors.dark;

  return (
    <NativeTabs
      backgroundColor={colors.background}
      indicatorColor={colors.accentSoft}
      iconColor={{ default: colors.textMuted, selected: colors.accent }}
      labelStyle={{
        default: { color: colors.textMuted },
        selected: { color: colors.accentText },
      }}>
      <NativeTabs.Trigger name="index">
        <NativeTabs.Trigger.Label>대시보드</NativeTabs.Trigger.Label>
        <NativeTabs.Trigger.Icon sf="square.grid.2x2" src={dashboard} renderingMode="template" />
      </NativeTabs.Trigger>
      <NativeTabs.Trigger name="signals">
        <NativeTabs.Trigger.Label>신호</NativeTabs.Trigger.Label>
        <NativeTabs.Trigger.Icon sf="bell" src={signals} renderingMode="template" />
      </NativeTabs.Trigger>
      <NativeTabs.Trigger name="orders">
        <NativeTabs.Trigger.Label>주문</NativeTabs.Trigger.Label>
        <NativeTabs.Trigger.Icon sf="checkmark.seal" src={orders} renderingMode="template" />
      </NativeTabs.Trigger>
      <NativeTabs.Trigger name="analysis">
        <NativeTabs.Trigger.Label>분석</NativeTabs.Trigger.Label>
        <NativeTabs.Trigger.Icon sf="chart.xyaxis.line" src={analysis} renderingMode="template" />
      </NativeTabs.Trigger>
    </NativeTabs>
  );
}
