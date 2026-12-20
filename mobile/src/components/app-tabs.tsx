import { NativeTabs } from 'expo-router/native-tabs';

import { Colors } from '@/constants/theme';

const home = require('@/assets/images/tabIcons/home.png');
const signals = require('@/assets/images/tabIcons/signals.png');
const strategies = require('@/assets/images/tabIcons/strategies.png');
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
        <NativeTabs.Trigger.Label>홈</NativeTabs.Trigger.Label>
        <NativeTabs.Trigger.Icon sf="house" src={home} renderingMode="template" />
      </NativeTabs.Trigger>
      <NativeTabs.Trigger name="signals">
        <NativeTabs.Trigger.Label>신호</NativeTabs.Trigger.Label>
        <NativeTabs.Trigger.Icon sf="bell" src={signals} renderingMode="template" />
      </NativeTabs.Trigger>
      <NativeTabs.Trigger name="strategies">
        <NativeTabs.Trigger.Label>전략</NativeTabs.Trigger.Label>
        <NativeTabs.Trigger.Icon sf="slider.horizontal.3" src={strategies} renderingMode="template" />
      </NativeTabs.Trigger>
      <NativeTabs.Trigger name="analysis">
        <NativeTabs.Trigger.Label>분석</NativeTabs.Trigger.Label>
        <NativeTabs.Trigger.Icon sf="chart.xyaxis.line" src={analysis} renderingMode="template" />
      </NativeTabs.Trigger>
    </NativeTabs>
  );
}
