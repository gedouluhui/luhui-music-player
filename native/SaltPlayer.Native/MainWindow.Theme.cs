using Microsoft.UI;
using Microsoft.UI.Windowing;
using Microsoft.UI.Xaml;
using SaltPlayer.Native.Services;
using Windows.UI;
using Windows.UI.ViewManagement;

namespace SaltPlayer.Native;

public sealed partial class MainWindow : Window
{
    private void InitThemeWatcher()
    {
        try
        {
            _uiSettings = new UISettings();
            _uiSettings.ColorValuesChanged += (_, _) =>
            {
                if (_theme != "system") return;
                DispatcherQueue.TryEnqueue(() =>
                {
                    if (_theme == "system") ApplyTheme("system");
                });
            };
        }
        catch
        {
            _uiSettings = null;
        }
        _lastHighContrast = ThemePalette.IsHighContrast();
        _highContrastPoll.Tick += (_, _) =>
        {
            var current = ThemePalette.IsHighContrast();
            if (current == _lastHighContrast) return;
            _lastHighContrast = current;
            ApplyTheme(_theme);
        };
        _highContrastPoll.Start();
    }

    private void ApplyTheme(string theme)
    {
        _theme = theme is "light" or "system" ? theme : "dark";
        var light = _theme == "light" || (_theme == "system" && SystemPrefersLight());
        RootGrid.RequestedTheme = light ? ElementTheme.Light : ElementTheme.Dark;
        var highContrast = ThemePalette.IsHighContrast();
        ThemePalette.Apply(light, highContrast);
        NoiseLayer.Visibility = highContrast ? Visibility.Collapsed : Visibility.Visible;
        NoiseLayer.Opacity = light ? 0.12 : 0.32;
        ApplyTitleBarColors(light);
        _mini?.ApplyTheme(light);
        if (ComboTag(SetTheme) != _theme)
        {
            var guard = _settingsPopulating;
            _settingsPopulating = true;
            SelectByTag(SetTheme, _theme);
            _settingsPopulating = guard;
        }
        Trace($"theme {_theme} light={light}");
    }

    private static bool SystemPrefersLight()
    {
        try
        {
            var value = Microsoft.Win32.Registry.GetValue(
                @"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                "AppsUseLightTheme", 0);
            return value is int v && v != 0;
        }
        catch
        {
            return false;
        }
    }

    private void ApplyTitleBarColors(bool light)
    {
        var bar = AppWindow.TitleBar;
        bar.ButtonBackgroundColor = Colors.Transparent;
        bar.ButtonInactiveBackgroundColor = Colors.Transparent;
        bar.ButtonHoverBackgroundColor = light
            ? Color.FromArgb(0x16, 0x00, 0x00, 0x00)
            : Color.FromArgb(0x1C, 0xFF, 0xFF, 0xFF);
        bar.ButtonPressedBackgroundColor = light
            ? Color.FromArgb(0x26, 0x00, 0x00, 0x00)
            : Color.FromArgb(0x30, 0xFF, 0xFF, 0xFF);
        bar.ButtonForegroundColor = light
            ? Color.FromArgb(0xFF, 0x56, 0x5D, 0x6B)
            : Color.FromArgb(0xFF, 0xA7, 0xAE, 0xBC);
        bar.ButtonInactiveForegroundColor = light
            ? Color.FromArgb(0xFF, 0x9A, 0xA1, 0xAE)
            : Color.FromArgb(0xFF, 0x5C, 0x64, 0x72);
        bar.ButtonHoverForegroundColor = light
            ? Color.FromArgb(0xFF, 0x19, 0x1C, 0x22)
            : Color.FromArgb(0xFF, 0xF4, 0xF5, 0xF8);
    }
}
