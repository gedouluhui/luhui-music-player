using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using SaltPlayer.Native.Models;

namespace SaltPlayer.Native;

public sealed partial class MainWindow : Window
{
    private async void BackupLibrary_Click(object sender, RoutedEventArgs e)
    {
        try
        {
            var resp = await _api!.PostAsync<OkResponse>("backup/create", new { });
            ShowToast(resp.Ok ? "曲库备份完成" : "曲库备份失败");
        }
        catch (Exception ex) { ShowToast("备份失败：" + ex.Message); }
    }

    private async void CheckIntegrity_Click(object sender, RoutedEventArgs e)
    {
        try
        {
            var resp = await _api!.GetAsync<BackupStatusResponse>("backup/status");
            ShowToast(resp.Integrity.Ok ? "曲库完整性检查通过" : "曲库异常：" + resp.Integrity.Detail);
        }
        catch (Exception ex) { ShowToast("检查失败：" + ex.Message); }
    }

    private async void RestoreBackup_Click(object sender, RoutedEventArgs e)
    {
        try
        {
            var status = await _api!.GetAsync<BackupStatusResponse>("backup/status");
            var latest = status.Backups.FirstOrDefault();
            if (latest is null) { ShowToast("还没有可恢复的备份"); return; }
            var dialog = new ContentDialog
            {
                Title = "恢复最近备份",
                Content = "当前曲库会被替换，原数据库会另存为损坏备份。确定继续吗？",
                PrimaryButtonText = "恢复",
                CloseButtonText = "取消",
                DefaultButton = ContentDialogButton.Close,
                XamlRoot = Content.XamlRoot,
            };
            if (await dialog.ShowAsync() != ContentDialogResult.Primary) return;
            var resp = await _api!.PostAsync<OkResponse>("backup/restore", new { path = latest.Path });
            if (!resp.Ok) { ShowToast("恢复失败"); return; }
            await ReloadLibraryAsync();
            ShowToast("已恢复最近备份");
        }
        catch (Exception ex) { ShowToast("恢复失败：" + ex.Message); }
    }
}
