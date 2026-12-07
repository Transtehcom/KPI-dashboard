#import <AppKit/AppKit.h>
#import <ApplicationServices/ApplicationServices.h>
#import <Carbon/Carbon.h>

@interface GoatWindow : NSPanel
@end
@implementation GoatWindow
- (BOOL)canBecomeKeyWindow { return NO; }
- (BOOL)canBecomeMainWindow { return NO; }
@end

#include "scene.h"

@interface GoatView : NSView
@property(strong) NSSound *voice;
@property BOOL muted,dragged;
@property CGContextRef surface;
@end

static NSTimeInterval now(void) { return NSProcessInfo.processInfo.systemUptime; }

@implementation GoatView
- (BOOL)acceptsFirstMouse:(NSEvent *)event { return YES; }
- (instancetype)initWithFrame:(NSRect)frame {
    if ((self=[super initWithFrame:frame])) {
        pet_init();
        CGColorSpaceRef color=CGColorSpaceCreateDeviceRGB();
        _surface=CGBitmapContextCreate((void *)pet_pixels(),PET_W,PET_H,8,PET_W*4,color,
            kCGImageAlphaPremultipliedFirst|kCGBitmapByteOrder32Little);
        CGColorSpaceRelease(color);
        if (!_surface) return nil;
    }
    return self;
}
- (void)dealloc { if (_surface) CGContextRelease(_surface); }
- (void)drawRect:(NSRect)dirty {
    CGImageRef frame=CGBitmapContextCreateImage(_surface);
    CGContextRef ctx=NSGraphicsContext.currentContext.CGContext;
    CGContextClearRect(ctx,self.bounds);
    CGContextSetInterpolationQuality(ctx,kCGInterpolationHigh);
    CGContextDrawImage(ctx,self.bounds,frame);
    CGImageRelease(frame);
}
- (void)mouseDown:(NSEvent *)event {
    self.dragged=YES;
    [self.window performWindowDragWithEvent:event];
}
@end
static BOOL passwordField(AXUIElementRef system) {
    if (IsSecureEventInputEnabled()) return YES;
    CFTypeRef focus = NULL, role = NULL;
    BOOL password = NO;
    if (AXUIElementCopyAttributeValue(system,kAXFocusedUIElementAttribute,&focus)==kAXErrorSuccess && focus) {
        if (CFGetTypeID(focus)==AXUIElementGetTypeID() &&
            AXUIElementCopyAttributeValue((AXUIElementRef)focus,kAXSubroleAttribute,&role)==kAXErrorSuccess && role) {
            password = CFEqual(role,kAXSecureTextFieldSubrole);
            CFRelease(role);
        }
        CFRelease(focus);
    }
    return password;
}

@interface PetApp : NSObject <NSApplicationDelegate>
@property(strong) GoatWindow *window;
@property(strong) GoatView *pet;
@property(strong) NSArray<NSArray<NSString *> *> *keys;
@property(strong) NSMutableIndexSet *held;

@property NSTimeInterval lastFrame, nextFocusCheck;
@property BOOL shield, canRead;
@property AXUIElementRef system;
@end

@implementation PetApp
- (void)applicationDidFinishLaunching:(NSNotification *)note {
    NSString *assets = NSBundle.mainBundle.resourcePath;
    NSString *list = [NSString stringWithContentsOfFile:[assets stringByAppendingPathComponent:@"keys.txt"]
        encoding:NSUTF8StringEncoding error:nil];
    NSMutableArray *keys = [NSMutableArray array];
    for (NSString *line in [list componentsSeparatedByString:@"\n"]) {
        NSArray *pair = [line componentsSeparatedByString:@" "];
        if (pair.count==2) [keys addObject:pair];
    }
    if (!keys.count) {
        NSAlert *alert = [[NSAlert alloc] init];
        alert.messageText = @"Повреждены изображения питомца. Распакуйте приложение заново.";
        [alert runModal]; [NSApp terminate:nil]; return;
    }
    self.keys = keys;
    self.held = [NSMutableIndexSet indexSet];
    self.system = AXUIElementCreateSystemWide();
    AXUIElementSetMessagingTimeout(self.system,0.12);
    NSRect screen = NSScreen.mainScreen.visibleFrame;
    self.window = [[GoatWindow alloc] initWithContentRect:NSMakeRect(NSMaxX(screen)-372,NSMinY(screen)+8,360,360.0*PET_H/PET_W)
        styleMask:NSWindowStyleMaskBorderless|NSWindowStyleMaskNonactivatingPanel
        backing:NSBackingStoreBuffered defer:NO];
    self.window.opaque = NO;
    self.window.backgroundColor = NSColor.clearColor;
    self.window.hasShadow = NO;
    self.window.level = NSFloatingWindowLevel;
    self.window.hidesOnDeactivate = NO;
    self.window.collectionBehavior = NSWindowCollectionBehaviorCanJoinAllSpaces|NSWindowCollectionBehaviorFullScreenAuxiliary;
    self.window.acceptsMouseMovedEvents = YES;
    self.pet = [[GoatView alloc] initWithFrame:NSMakeRect(0,0,360,360.0*PET_H/PET_W)];


    self.pet.voice = [[NSSound alloc] initWithContentsOfFile:[assets stringByAppendingPathComponent:@"voice.wav"] byReference:NO];
    NSMenu *menu = [[NSMenu alloc] init];
    [menu addItemWithTitle:@"Поиск в интернете" action:@selector(searchWeb:) keyEquivalent:@""].target = self;
    NSMenuItem *sound = [menu addItemWithTitle:@"Звук" action:@selector(sound:) keyEquivalent:@""];
    sound.target = self; sound.state = NSControlStateValueOn;
    NSMenuItem *access = [menu addItemWithTitle:@"Разрешения для клавиатуры…" action:@selector(access:) keyEquivalent:@""];
    access.target = self;
    [menu addItem:NSMenuItem.separatorItem];
    [menu addItemWithTitle:@"Закрыть питомца" action:@selector(terminate:) keyEquivalent:@""].target = NSApp;
    self.pet.menu = menu;
    self.window.contentView = self.pet;
    [self.window orderFrontRegardless];
    [NSTimer scheduledTimerWithTimeInterval:0.024 target:self selector:@selector(tick:) userInfo:nil repeats:YES];
}
- (void)searchWeb:(id)sender {
    NSAlert *prompt = [[NSAlert alloc] init];
    prompt.messageText = @"Поиск в интернете";
    prompt.informativeText = @"Запрос для Яндекса";
    NSSearchField *field = [[NSSearchField alloc] initWithFrame:NSMakeRect(0,0,300,26)];
    prompt.accessoryView = field;
    [prompt addButtonWithTitle:@"Найти"];
    [prompt addButtonWithTitle:@"Отмена"];
    prompt.window.initialFirstResponder = field;
    [NSApp activateIgnoringOtherApps:YES];
    if ([prompt runModal] != NSAlertFirstButtonReturn) return;
    NSString *query = [field.stringValue stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
    if (!query.length) return;
    NSString *encoded = [query stringByAddingPercentEncodingWithAllowedCharacters:NSCharacterSet.alphanumericCharacterSet];
    NSURL *url = [NSURL URLWithString:[@"https://yandex.ru/search/?text=" stringByAppendingString:encoded]];
    if (![NSWorkspace.sharedWorkspace openURL:url]) NSBeep();
}
- (void)sound:(NSMenuItem *)item {
    self.pet.muted = !self.pet.muted;
    item.state = self.pet.muted ? NSControlStateValueOff : NSControlStateValueOn;
    if (self.pet.muted) [self.pet.voice stop];
}
- (void)access:(id)sender {
    if (!CGPreflightListenEventAccess()) CGRequestListenEventAccess();
    NSDictionary *options = @{(__bridge NSString *)kAXTrustedCheckOptionPrompt:@YES};
    AXIsProcessTrustedWithOptions((__bridge CFDictionaryRef)options);
}
- (void)tick:(NSTimer *)timer {
    NSTimeInterval t = now();
    if (t >= self.nextFocusCheck) {
        self.nextFocusCheck = t+0.12;
        self.canRead = CGPreflightListenEventAccess();
        self.shield = passwordField(self.system);
    }
    BOOL protect=self.shield || IsSecureEventInputEnabled();
    int key=0;
    if (protect || !self.canRead) [self.held removeAllIndexes];
    if (self.canRead && !protect) {
        for (NSArray<NSString *> *pair in self.keys) {
            NSUInteger code = pair[1].integerValue;
            BOOL down = CGEventSourceKeyState(kCGEventSourceStateCombinedSessionState,(CGKeyCode)code);
            if (!down) [self.held removeIndex:code];
            else if (![self.held containsIndex:code]) {
                [self.held addIndex:code];
                key=pair[0].intValue;
            }
        }
    }
    NSPoint pos=[self.pet convertPoint:self.window.mouseLocationOutsideOfEventStream fromView:nil];
    NSSize size=self.pet.bounds.size;
    BOOL bleat=pet_step(t-self.lastFrame,pos.x*PET_W/size.width,(size.height-pos.y)*PET_H/size.height,self.pet.dragged,protect,key);
    self.lastFrame=t; self.pet.dragged=NO;
    if (bleat && !self.pet.muted) [self.pet.voice play];
    self.pet.needsDisplay=YES;
}
- (void)applicationWillTerminate:(NSNotification *)note { if (self.system) CFRelease(self.system); }
@end

int main(void) {
    @autoreleasepool {
        NSApplication *app = NSApplication.sharedApplication;
        PetApp *delegate = [[PetApp alloc] init];
        app.delegate = delegate;
        [app setActivationPolicy:NSApplicationActivationPolicyAccessory];
        [app run];
        (void)delegate.window;
    }
    return 0;
}
