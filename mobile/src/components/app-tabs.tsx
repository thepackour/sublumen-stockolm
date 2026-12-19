import { NativeTabs } from 'expo-router/native-tabs';
import { useColorScheme } from 'react-native';

import { Colors } from '@/constants/theme';

const home = require('@/assets/images/tabIcons/home.png');
const explore = require('@/assets/images/tabIcons/explore.png');

export default function AppTabs() {
  const scheme = useColorScheme();
  const colors = Colors[scheme === 'dark' ? 'dark' : 'light'];

  return (
    <NativeTabs
      backgroundColor={colors.background}
      indicatorColor={colors.backgroundElement}
      labelStyle={{ selected: { color: colors.text } }}>
      <NativeTabs.Trigger name="index">
        <NativeTabs.Trigger.Label>홈</NativeTabs.Trigger.Label>
        <NativeTabs.Trigger.Icon sf="house" src={home} renderingMode="template" />
      </NativeTabs.Trigger>
      <NativeTabs.Trigger name="signals">
        <NativeTabs.Trigger.Label>신호함</NativeTabs.Trigger.Label>
        <NativeTabs.Trigger.Icon sf="bell" src={explore} renderingMode="template" />
      </NativeTabs.Trigger>
      <NativeTabs.Trigger name="strategies">
        <NativeTabs.Trigger.Label>전략</NativeTabs.Trigger.Label>
        <NativeTabs.Trigger.Icon sf="slider.horizontal.3" src={explore} renderingMode="template" />
      </NativeTabs.Trigger>
      <NativeTabs.Trigger name="analysis">
        <NativeTabs.Trigger.Label>분석</NativeTabs.Trigger.Label>
        <NativeTabs.Trigger.Icon sf="chart.xyaxis.line" src={explore} renderingMode="template" />
      </NativeTabs.Trigger>
    </NativeTabs>
  );
}
