#!/bin/sh
# GS705B 无损开机自启脚本（由 /etc/init.d/rcS -> /etc/test.sh 自动拉起）
# 恢复原厂只需删除 /var/upgrade/test.sh 并重启


# 等待最多 8 秒看原厂 manager 是否已拉起 wlan0
i=0
while [ $i -lt 8 ]; do
    if ifconfig wlan0 2>/dev/null | grep -q "inet addr:"; then
        break
    fi
    sleep 1
    i=$((i + 1))
done

# 若 wlan0 还未出现，主动加载触屏与 Wi-Fi 驱动
if ! ifconfig wlan0 >/dev/null 2>&1; then
    /etc/init.d/rcS load_other_kmodule >/dev/null 2>&1
    sleep 2
fi

# 确保 wifiNetd 在运行以连接已保存的 Wi-Fi
if ! pidof wifiNetd >/dev/null 2>&1; then
    /usr/bin/wifiNetd </dev/null >/dev/null 2>&1 &
    sleep 3
fi

# 若仍无 IPv4 地址，主动拉起 DHCP
if ! ifconfig wlan0 2>/dev/null | grep -q "inet addr:"; then
    udhcpc -s /etc/udhcpc.script -i wlan0 -b >/dev/null 2>&1 &
    j=0
    while [ $j -lt 15 ]; do
        if ifconfig wlan0 2>/dev/null | grep -q "inet addr:"; then
            break
        fi
        sleep 1
        j=$((j + 1))
    done
fi

# 停止已失效的原厂云服务、关机充电监控(poweron)与旧界面（保留 wifiNetd、wpa_supplicant、udhcpc、adbd）
killall -9 manager poweron launcher audio_service sair olmedia_service mqtt_handle mqtt_custom_server music_player smart_player gs705b-ai 2>/dev/null

# 启动新的 AI 瘦客户端（自动接管硬件看门狗、功放与屏幕）
/var/upgrade/gs705b-cloud-start -cloud-config /var/upgrade/gs705b-cloud.json </dev/null >/tmp/gs705b-ai.log 2>&1 &
