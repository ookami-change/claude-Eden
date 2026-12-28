// Exercise the compatibility build without a VM, control socket, pasteboard or visible window.
#define WORKSPACE_FILE_RECEIVER 1
#define main WorkspaceApplicationMain
#import "../src/macos/main.m"
#undef main
#include <assert.h>

@interface PanelStatusFixture : ConsoleHost
@property(copy) NSDictionary *response;
@end

@implementation PanelStatusFixture
- (void)reply:(NSDictionary*)obj fd:(int)fd {
    (void)fd;
    NSData *wire=[NSJSONSerialization dataWithJSONObject:obj options:0 error:NULL];
    self.response=[NSJSONSerialization JSONObjectWithData:wire options:0 error:NULL];
}
- (void)checkReady:(BOOL)expected {
    [self handleControl:-1 data:[@"{\"op\":\"status\"}" dataUsingEncoding:NSUTF8StringEncoding]];
    // Python's strict startup check rejects JSON integers, including 0 and 1.
    for(NSString *key in @[@"panel_ready",@"startup_ready"]){
        NSNumber *flag=self.response[key];
        assert(flag && CFGetTypeID((__bridge CFTypeRef)flag)==CFBooleanGetTypeID());
    }
    assert([self.response[@"panel_ready"]boolValue]);
    assert([self.response[@"startup_ready"]boolValue]==expected);
}
@end

int main(void) {
    @autoreleasepool {
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyProhibited];
        WorkspacePanel *controls=[WorkspacePanel new];
        [controls preparePanel];
        NSPanel *panel=controls.panel;
        [controls preparePanel];
        assert(panel && panel==controls.panel && !panel.visible);
        assert([controls.mode isEqual:@"off"] && !controls.session && !controls.report.editable);
        NSMutableSet *actions=[NSMutableSet set];
        for(NSView *view in panel.contentView.subviews){
            if(![view isKindOfClass:NSButton.class])continue;
            NSButton *button=(NSButton *)view;
            assert(button.target==controls && button.action==@selector(choose:));
            assert(NSContainsRect(panel.contentView.bounds,button.frame));
            [actions addObject:button.identifier];
        }
        NSSet *expected=[NSSet setWithArray:@[@"ssh on",@"ssh off",@"clipboard both",@"clipboard off",
             @"autostart ssh",@"autostart clipboard",@"sharing",@"restore"]];
        assert([actions isEqual:expected]);
        assert(controls.startupButtons.count==2 && !controls.startupButtons[@"ssh"].enabled);
        assert(controls.unlock.hidden);
        rootPath=[NSTemporaryDirectory() stringByAppendingPathComponent:NSUUID.UUID.UUIDString];
        PanelStatusFixture *host=[PanelStatusFixture new];
        host.controls=controls;
        [host checkReady:NO];
        controls.pendingStartup=2;
        [host checkReady:YES];
        host.headless=YES;
        [host checkReady:NO];
        host.headless=NO;host.shuttingDown=YES;
        [host checkReady:NO];
        puts("Verified two sharing rows, startup choices, status refresh and legacy unlock");
    }
}
