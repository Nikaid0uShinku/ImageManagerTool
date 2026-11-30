using System;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;

internal sealed class MediaWindow : Window
{
    internal readonly MediaElement Playback;
    private readonly Button play;
    private readonly Slider timeline;
    private readonly TextBlock time;
    private bool playing;
    private bool seeking;

    internal MediaWindow(string path, bool light, bool audio)
    {
        Title = Path.GetFileName(path);
        Width = audio ? 530 : 940;
        Height = audio ? 185 : 620;
        MinWidth = 420;
        MinHeight = audio ? 160 : 300;
        WindowStartupLocation = WindowStartupLocation.CenterScreen;
        FontFamily = new FontFamily("Microsoft YaHei UI");
        FontSize = 13;
        Background = light ? Brushes.WhiteSmoke : new SolidColorBrush(Color.FromRgb(23, 25, 28));
        Foreground = light ? Brushes.Black : Brushes.WhiteSmoke;

        var layout = new DockPanel();
        Content = layout;
        var controls = new DockPanel { Margin = new Thickness(12) };
        DockPanel.SetDock(controls, Dock.Bottom);
        layout.Children.Add(controls);
        play = new Button { Content = "暂停", MinWidth = 54, Padding = new Thickness(7, 4, 7, 4), IsEnabled = false };
        play.Click += delegate { Toggle(); };
        DockPanel.SetDock(play, Dock.Left);
        controls.Children.Add(play);

        var volume = new Slider { Minimum = 0, Maximum = 1, Value = .75, Width = 68,
                                  Margin = new Thickness(8, 0, 0, 0), VerticalAlignment = VerticalAlignment.Center,
                                  ToolTip = "音量" };
        DockPanel.SetDock(volume, Dock.Right);
        controls.Children.Add(volume);
        time = new TextBlock { Text = "--:--", Margin = new Thickness(8, 0, 5, 0), VerticalAlignment = VerticalAlignment.Center };
        DockPanel.SetDock(time, Dock.Right);
        controls.Children.Add(time);
        timeline = new Slider { Minimum = 0, Maximum = 1, IsEnabled = false, IsMoveToPointEnabled = true,
                                VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(8, 0, 0, 0) };
        controls.Children.Add(timeline);

        var stage = new Grid { Background = audio ? Background : Brushes.Black };
        layout.Children.Add(stage);
        Playback = new MediaElement { LoadedBehavior = MediaState.Manual, UnloadedBehavior = MediaState.Close,
                                      Stretch = Stretch.Uniform, Volume = volume.Value, ScrubbingEnabled = true };
        stage.Children.Add(Playback);
        var notice = new TextBlock { Text = audio ? "正在打开音频…" : "正在打开视频…", Foreground = audio ? Foreground : Brushes.White,
                                    TextWrapping = TextWrapping.Wrap, TextAlignment = TextAlignment.Center,
                                    HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center,
                                    Margin = new Thickness(16) };
        stage.Children.Add(notice);

        volume.ValueChanged += delegate { Playback.Volume = volume.Value; };
        timeline.AddHandler(Thumb.DragStartedEvent, new DragStartedEventHandler(delegate { seeking = true; }));
        timeline.AddHandler(Thumb.DragCompletedEvent, new DragCompletedEventHandler(delegate {
            seeking = false;
            Playback.Position = TimeSpan.FromSeconds(timeline.Value);
        }));
        timeline.PreviewMouseLeftButtonUp += delegate {
            if (timeline.IsEnabled) Playback.Position = TimeSpan.FromSeconds(timeline.Value);
        };
        Playback.MediaOpened += delegate {
            play.IsEnabled = true;
            notice.Text = audio ? Path.GetFileName(path) : "";
            if (Playback.NaturalDuration.HasTimeSpan) {
                timeline.Maximum = Playback.NaturalDuration.TimeSpan.TotalSeconds;
                timeline.IsEnabled = timeline.Maximum > 0;
            }
        };
        Playback.MediaEnded += delegate { Playback.Position = TimeSpan.Zero; Playback.Pause(); SetPlaying(false); };
        Playback.MediaFailed += delegate {
            play.IsEnabled = timeline.IsEnabled = false;
            notice.Text = "Windows 无法播放此文件。可以在资源管理器中使用其他播放器打开。";
        };
        var timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(125) };
        timer.Tick += delegate {
            if (!timeline.IsEnabled) return;
            if (!seeking) timeline.Value = Playback.Position.TotalSeconds;
            time.Text = Clock(timeline.Value) + " / " + Clock(timeline.Maximum);
        };
        Loaded += delegate {
            Playback.Source = new Uri(Path.GetFullPath(path));
            Playback.Play();
            SetPlaying(true);
            timer.Start();
        };
        Closed += delegate { timer.Stop(); Playback.Close(); };
        PreviewKeyDown += (sender, key) => {
            if (key.Key == Key.Escape) Close();
            else if (key.Key == Key.Space && play.IsEnabled && !play.IsKeyboardFocused) { Toggle(); key.Handled = true; }
        };
    }

    private static string Clock(double seconds)
    {
        var total = (int)Math.Max(0, seconds);
        return (total / 60).ToString("00") + ":" + (total % 60).ToString("00");
    }

    private void Toggle()
    {
        if (playing) Playback.Pause();
        else Playback.Play();
        SetPlaying(!playing);
    }

    private void SetPlaying(bool state)
    {
        playing = state;
        play.Content = state ? "暂停" : "播放";
    }

    [STAThread]
    private static void Main(string[] args)
    {
        if (args.Length != 3 || !File.Exists(args[0])) return;
        new Application().Run(new MediaWindow(args[0], args[1] == "light", args[2] == "audio"));
    }
}
