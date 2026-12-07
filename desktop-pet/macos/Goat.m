#import <AppKit/AppKit.h>
#import <ApplicationServices/ApplicationServices.h>
#import <Carbon/Carbon.h>

@interface GoatWindow : NSPanel
@end
@implementation GoatWindow
- (BOOL)canBecomeKeyWindow { return NO; }
- (BOOL)canBecomeMainWindow { return NO; }
@end

@interface GoatView : NSView
@property(copy) NSDictionary<NSString *, NSImage *> *frames;
@property(copy) NSString *pose;
@property(strong) NSSound *voice;
@property BOOL muted;
@property NSPoint lastStroke;
@property NSTimeInterval petUntil, lastSound;
@end

static NSTimeInterval now(void) { return NSProcessInfo.processInfo.systemUptime; }

@implementation GoatView
- (BOOL)isFlipped { return YES; }
- (BOOL)acceptsFirstMouse:(NSEvent *)event { return YES; }
- (void)setPose:(NSString *)value {
    if ([_pose isEqualToString:value]) return;
    _pose = [value copy];
    self.needsDisplay = YES;
}
- (void)drawRect:(NSRect)dirty {
    [self.frames[self.pose] drawInRect:self.bounds fromRect:NSZeroRect
        operation:NSCompositingOperationSourceOver fraction:1 respectFlipped:YES hints:nil];
}
- (void)updateTrackingAreas {
    [super updateTrackingAreas];
    for (NSTrackingArea *area in self.trackingAreas.copy) [self removeTrackingArea:area];
    [self addTrackingArea:[[NSTrackingArea alloc] initWithRect:NSZeroRect
        options:NSTrackingMouseMoved|NSTrackingActiveAlways|NSTrackingInVisibleRect
        owner:self userInfo:nil]];
}
- (void)mouseMoved:(NSEvent *)event {
    NSPoint p = [self convertPoint:event.locationInWindow fromView:nil];
    if (!NSPointInRect(p, NSMakeRect(90,44,142,99)) ||
        hypot(p.x-self.lastStroke.x,p.y-self.lastStroke.y)<4) return;
    self.lastStroke = p;
    self.petUntil = now()+0.55;
    if (!self.muted && ![self.pose isEqualToString:@"hide"] && now()-self.lastSound>1.15) {
        self.lastSound = now();
        [self.voice play];
    }
}
- (void)mouseDown:(NSEvent *)event { [self.window performWindowDragWithEvent:event]; }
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
@property(copy) NSString *keyPose;
@property NSTimeInterval keyUntil, nextFocusCheck;
@property BOOL shield, canRead;
@property AXUIElementRef system;
@end

@implementation PetApp
- (void)applicationDidFinishLaunching:(NSNotification *)note {
    NSString *assets = NSBundle.mainBundle.resourcePath;
    NSMutableDictionary *images = [NSMutableDictionary dictionary];
    for (NSString *name in [[NSFileManager defaultManager] contentsOfDirectoryAtPath:assets error:nil]) {
        if (![name.pathExtension isEqualToString:@"png"]) continue;
        NSImage *image = [[NSImage alloc] initWithContentsOfFile:[assets stringByAppendingPathComponent:name]];
        if (image) images[name.stringByDeletingPathExtension] = image;
    }
    NSString *list = [NSString stringWithContentsOfFile:[assets stringByAppendingPathComponent:@"keys.txt"]
        encoding:NSUTF8StringEncoding error:nil];
    NSMutableArray *keys = [NSMutableArray array];
    for (NSString *line in [list componentsSeparatedByString:@"\n"]) {
        NSArray *pair = [line componentsSeparatedByString:@" "];
        if (pair.count==2) [keys addObject:pair];
    }
    if (!images[@"idle"] || !keys.count || images.count!=keys.count+5) {
        NSAlert *alert = [[NSAlert alloc] init];
        alert.messageText = @"Повреждены изображения питомца. Распакуйте приложение заново.";
        [alert runModal]; [NSApp terminate:nil]; return;
    }
    self.keys = keys;
    self.held = [NSMutableIndexSet indexSet];
    self.system = AXUIElementCreateSystemWide();
    AXUIElementSetMessagingTimeout(self.system,0.12);
    NSRect screen = NSScreen.mainScreen.visibleFrame;
    self.window = [[GoatWindow alloc] initWithContentRect:NSMakeRect(NSMaxX(screen)-336,NSMinY(screen)+8,324,246)
        styleMask:NSWindowStyleMaskBorderless|NSWindowStyleMaskNonactivatingPanel
        backing:NSBackingStoreBuffered defer:NO];
    self.window.opaque = NO;
    self.window.backgroundColor = NSColor.clearColor;
    self.window.hasShadow = NO;
    self.window.level = NSFloatingWindowLevel;
    self.window.hidesOnDeactivate = NO;
    self.window.collectionBehavior = NSWindowCollectionBehaviorCanJoinAllSpaces|NSWindowCollectionBehaviorFullScreenAuxiliary;
    self.window.acceptsMouseMovedEvents = YES;
    self.pet = [[GoatView alloc] initWithFrame:NSMakeRect(0,0,324,246)];
    self.pet.frames = images;
    self.pet.pose = @"idle";
    self.pet.voice = [[NSSound alloc] initWithContentsOfFile:[assets stringByAppendingPathComponent:@"voice.wav"] byReference:NO];
    NSMenu *menu = [[NSMenu alloc] init];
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
    if (self.shield || IsSecureEventInputEnabled()) {
        [self.held removeAllIndexes]; self.keyUntil = 0; self.pet.pose = @"hide"; return;
    }
    if (self.canRead) {
        for (NSArray<NSString *> *pair in self.keys) {
            NSUInteger code = pair[1].integerValue;
            BOOL down = CGEventSourceKeyState(kCGEventSourceStateCombinedSessionState,(CGKeyCode)code);
            if (!down) [self.held removeIndex:code];
            else if (![self.held containsIndex:code]) {
                [self.held addIndex:code];
                self.keyPose = [@"k" stringByAppendingString:pair[0]];
                self.keyUntil = t+0.13;
            }
        }
    }
    self.pet.pose = t<self.pet.petUntil ? @"pet" : t<self.keyUntil ? self.keyPose :
        fmod(t,4.1)<0.145 ? @"blink" : fmod(t,1.6)<0.8 ? @"breathe" : @"idle";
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
