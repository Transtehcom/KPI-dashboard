#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>

static NSString *const DashboardAddress = @"https://kpi.transtehcom.ru:8443/";

static BOOL IsDashboard(NSURL *url) {
    return [url.scheme.lowercaseString isEqualToString:@"https"]
        && [url.host.lowercaseString isEqualToString:@"kpi.transtehcom.ru"]
        && url.port.integerValue == 8443 && !url.user && !url.password;
}

static NSAlert *Notice(NSString *title, NSString *details) {
    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = title;
    alert.informativeText = details ?: @"";
    return alert;
}

@interface Dashboard : NSObject <NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate>
@property (strong) NSWindow *window;
@property (strong) WKWebView *web;
@property (strong) NSMapTable<WKDownload *, NSURL *> *downloadFiles;
@end

@implementation Dashboard

- (void)openDashboard:(id)sender {
    [self.web loadRequest:[NSURLRequest requestWithURL:[NSURL URLWithString:DashboardAddress]]];
}

- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    NSMenu *bar = [[NSMenu alloc] init];
    NSMenuItem *appItem = [bar addItemWithTitle:@"" action:NULL keyEquivalent:@""];
    NSMenu *appMenu = [[NSMenu alloc] initWithTitle:@"Транстехком KPI"];
    appItem.submenu = appMenu;
    NSMenuItem *refresh = [appMenu addItemWithTitle:@"Открыть дашборд" action:@selector(openDashboard:) keyEquivalent:@"r"];
    refresh.target = self;
    [appMenu addItemWithTitle:@"Закрыть окно" action:@selector(performClose:) keyEquivalent:@"w"];
    [appMenu addItemWithTitle:@"Выйти из приложения" action:@selector(terminate:) keyEquivalent:@"q"];
    NSMenuItem *editItem = [bar addItemWithTitle:@"Правка" action:NULL keyEquivalent:@""];
    NSMenu *edit = [[NSMenu alloc] initWithTitle:@"Правка"];
    editItem.submenu = edit;
    [edit addItemWithTitle:@"Отменить" action:@selector(undo:) keyEquivalent:@"z"];
    [edit addItemWithTitle:@"Вырезать" action:@selector(cut:) keyEquivalent:@"x"];
    [edit addItemWithTitle:@"Скопировать" action:@selector(copy:) keyEquivalent:@"c"];
    [edit addItemWithTitle:@"Вставить" action:@selector(paste:) keyEquivalent:@"v"];
    [edit addItemWithTitle:@"Выбрать всё" action:@selector(selectAll:) keyEquivalent:@"a"];
    NSApplication.sharedApplication.mainMenu = bar;

    self.downloadFiles = [NSMapTable strongToStrongObjectsMapTable];
    NSRect frame = NSMakeRect(0, 0, 1100, 720);
    self.window = [[NSWindow alloc] initWithContentRect:frame
        styleMask:NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskMiniaturizable | NSWindowStyleMaskResizable
        backing:NSBackingStoreBuffered defer:NO];
    self.window.releasedWhenClosed = NO;
    self.window.title = @"Транстехком KPI";
    self.web = [[WKWebView alloc] initWithFrame:frame configuration:[[WKWebViewConfiguration alloc] init]];
    self.web.navigationDelegate = self;
    self.web.UIDelegate = self;
    self.web.allowsBackForwardNavigationGestures = YES;
    self.window.contentView = self.web;
    [self.window center];
    [self.window makeKeyAndOrderFront:nil];
    [NSApplication.sharedApplication activateIgnoringOtherApps:YES];
    [self openDashboard:nil];
}

- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)sender { return YES; }

- (void)webView:(WKWebView *)web decidePolicyForNavigationAction:(WKNavigationAction *)action
    decisionHandler:(void (^)(WKNavigationActionPolicy))decide {
    NSURL *url = action.request.URL;
    BOOL dashboardBlob = [url.absoluteString hasPrefix:[@"blob:" stringByAppendingString:DashboardAddress]];
    if (IsDashboard(url) || dashboardBlob) {
        decide(action.shouldPerformDownload ? WKNavigationActionPolicyDownload : WKNavigationActionPolicyAllow);
        return;
    }
    if (([url.scheme isEqualToString:@"http"] || [url.scheme isEqualToString:@"https"])
        && action.navigationType == WKNavigationTypeLinkActivated) {
        [NSWorkspace.sharedWorkspace openURL:url];
    }
    decide(WKNavigationActionPolicyCancel);
}

- (WKWebView *)webView:(WKWebView *)web createWebViewWithConfiguration:(WKWebViewConfiguration *)configuration
    forNavigationAction:(WKNavigationAction *)action windowFeatures:(WKWindowFeatures *)features {
    if (IsDashboard(action.request.URL)) [web loadRequest:action.request];
    return nil;
}

- (void)webView:(WKWebView *)web didFailProvisionalNavigation:(WKNavigation *)navigation withError:(NSError *)error {
    if (error.code == NSURLErrorCancelled) return;
    NSAlert *alert = Notice(@"Не удалось открыть дашборд", error.localizedDescription);
    [alert addButtonWithTitle:@"Повторить"];
    [alert addButtonWithTitle:@"Закрыть"];
    [alert beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse reply) {
        if (reply == NSAlertFirstButtonReturn) [self openDashboard:nil];
    }];
}

- (void)webView:(WKWebView *)web runOpenPanelWithParameters:(WKOpenPanelParameters *)parameters
    initiatedByFrame:(WKFrameInfo *)frame completionHandler:(void (^)(NSArray<NSURL *> *))done {
    NSOpenPanel *panel = [NSOpenPanel openPanel];
    panel.allowsMultipleSelection = parameters.allowsMultipleSelection;
    panel.canChooseDirectories = parameters.allowsDirectories;
    [panel beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse reply) {
        done(reply == NSModalResponseOK ? panel.URLs : nil);
    }];
}

- (void)webView:(WKWebView *)web runJavaScriptAlertPanelWithMessage:(NSString *)message
    initiatedByFrame:(WKFrameInfo *)frame completionHandler:(void (^)(void))done {
    NSAlert *alert = Notice(@"Транстехком KPI", message);
    [alert addButtonWithTitle:@"ОК"];
    [alert beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse reply) { done(); }];
}

- (void)webView:(WKWebView *)web runJavaScriptConfirmPanelWithMessage:(NSString *)message
    initiatedByFrame:(WKFrameInfo *)frame completionHandler:(void (^)(BOOL))done {
    NSAlert *alert = Notice(@"Транстехком KPI", message);
    [alert addButtonWithTitle:@"ОК"];
    [alert addButtonWithTitle:@"Отмена"];
    [alert beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse reply) {
        done(reply == NSAlertFirstButtonReturn);
    }];
}

- (void)webView:(WKWebView *)web runJavaScriptTextInputPanelWithPrompt:(NSString *)prompt defaultText:(NSString *)defaultText
    initiatedByFrame:(WKFrameInfo *)frame completionHandler:(void (^)(NSString *))done {
    NSAlert *alert = Notice(@"Транстехком KPI", prompt);
    NSTextField *input = [[NSTextField alloc] initWithFrame:NSMakeRect(0, 0, 300, 24)];
    input.stringValue = defaultText ?: @"";
    alert.accessoryView = input;
    [alert addButtonWithTitle:@"ОК"];
    [alert addButtonWithTitle:@"Отмена"];
    [alert beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse reply) {
        done(reply == NSAlertFirstButtonReturn ? input.stringValue : nil);
    }];
}

- (void)webView:(WKWebView *)web decidePolicyForNavigationResponse:(WKNavigationResponse *)navigation
    decisionHandler:(void (^)(WKNavigationResponsePolicy))decide {
    NSURLResponse *response = navigation.response;
    NSString *disposition;
    if ([response isKindOfClass:[NSHTTPURLResponse class]]) {
        disposition = [(NSHTTPURLResponse *)response valueForHTTPHeaderField:@"Content-Disposition"];
    }
    BOOL download = !navigation.canShowMIMEType || [disposition.lowercaseString hasPrefix:@"attachment"];
    decide(download ? WKNavigationResponsePolicyDownload : WKNavigationResponsePolicyAllow);
}

- (void)webView:(WKWebView *)web navigationAction:(WKNavigationAction *)action didBecomeDownload:(WKDownload *)download {
    download.delegate = self;
}

- (void)webView:(WKWebView *)web navigationResponse:(WKNavigationResponse *)response didBecomeDownload:(WKDownload *)download {
    download.delegate = self;
}

- (void)download:(WKDownload *)download decideDestinationUsingResponse:(NSURLResponse *)response
    suggestedFilename:(NSString *)filename completionHandler:(void (^)(NSURL *))done {
    NSURL *directory = [[NSURL fileURLWithPath:NSTemporaryDirectory()] URLByAppendingPathComponent:NSUUID.UUID.UUIDString];
    NSError *error;
    if (![NSFileManager.defaultManager createDirectoryAtURL:directory withIntermediateDirectories:NO attributes:nil error:&error]) {
        [Notice(@"Не удалось скачать файл", error.localizedDescription) runModal];
        done(nil);
        return;
    }
    NSString *name = filename.lastPathComponent;
    if (!name.length || [name isEqualToString:@"."] || [name isEqualToString:@".."] || [name isEqualToString:@"/"]) name = @"Файл";
    NSURL *temporary = [directory URLByAppendingPathComponent:name];
    [self.downloadFiles setObject:temporary forKey:download];
    done(temporary);
}

- (void)discardDownload:(WKDownload *)download {
    NSURL *temporary = [self.downloadFiles objectForKey:download];
    if (temporary) [NSFileManager.defaultManager removeItemAtURL:temporary.URLByDeletingLastPathComponent error:NULL];
    [self.downloadFiles removeObjectForKey:download];
}

- (void)downloadDidFinish:(WKDownload *)download {
    NSURL *temporary = [self.downloadFiles objectForKey:download];
    if (!temporary) return;
    NSSavePanel *panel = [NSSavePanel savePanel];
    panel.nameFieldStringValue = temporary.lastPathComponent;
    [panel beginSheetModalForWindow:self.window completionHandler:^(NSModalResponse reply) {
        if (reply == NSModalResponseOK) {
            NSError *error;
            NSData *file = [NSData dataWithContentsOfURL:temporary options:NSDataReadingMappedIfSafe error:&error];
            if (!file || ![file writeToURL:panel.URL options:NSDataWritingAtomic error:&error])
                [Notice(@"Не удалось сохранить файл", error.localizedDescription) runModal];
        }
        [self discardDownload:download];
    }];
}

- (void)download:(WKDownload *)download didFailWithError:(NSError *)error resumeData:(NSData *)resumeData {
    [self discardDownload:download];
    if (error.code != NSURLErrorCancelled) [Notice(@"Не удалось скачать файл", error.localizedDescription) runModal];
}
@end

int main(void) {
    @autoreleasepool {
        NSApplication *app = NSApplication.sharedApplication;
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        __attribute__((objc_precise_lifetime)) Dashboard *delegate = [[Dashboard alloc] init];
        app.delegate = delegate;
        [app run];
    }
    return 0;
}
