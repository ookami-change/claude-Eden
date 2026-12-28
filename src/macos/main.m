#import <Cocoa/Cocoa.h>
#import <Virtualization/Virtualization.h>
#import "workspace-input.h"
#import "workspace-attention.h"
#ifdef WORKSPACE_FILE_RECEIVER
#import <CommonCrypto/CommonCrypto.h>
#endif
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/stat.h>
#include <sys/file.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <poll.h>
#include <unistd.h>
#include <fcntl.h>
#include <signal.h>
#include <libproc.h>

// No Ethernet, directory sharing, or generic host tunnel.
// Clipboard sharing is explicitly enabled by the person, on a private versioned console.
// The only external network channel is an opaque stream to the fixed egress proxy.
static NSString *rootPath;
#import "workspace-panel.h"
static BOOL running = YES;
static void Log(NSString *s) { fprintf(stderr, "%s\n", [s UTF8String]); fflush(stderr); }
static BOOL LiveLease(NSDictionary *lease) {
    for(NSString *field in @[@"allowed",@"valid_until_epoch",@"pid",@"forwarder_pid"])
        if(![lease[field] isKindOfClass:NSNumber.class])return NO;
    if(![lease[@"allowed"]isEqual:@YES] || [lease[@"valid_until_epoch"] doubleValue]<=NSDate.date.timeIntervalSince1970)return NO;
    pid_t forward=[lease[@"forwarder_pid"] intValue];if(forward<2||kill(forward,0)!=0)return NO;
    pid_t pid=[lease[@"pid"] intValue];char path[PROC_PIDPATHINFO_MAXSIZE]={0};
    if(pid<2 || kill(pid,0)!=0 || proc_pidpath(pid,path,sizeof(path))<=0)return NO;
    NSString *core=[[rootPath stringByDeletingLastPathComponent]stringByAppendingPathComponent:@"bin/mihomo"];
    return [core isEqualToString:[NSString stringWithUTF8String:path]];
}
static BOOL CheckBridgeLease(void) {
    NSData *data=[NSData dataWithContentsOfFile:[rootPath stringByAppendingPathComponent:@"bridge-lease.json"]];
    NSDictionary *lease=data?[NSJSONSerialization JSONObjectWithData:data options:0 error:NULL]:nil;
    return [lease isKindOfClass:NSDictionary.class] && LiveLease(lease);
}

// No raw proxy errors, addresses or node names in the overlay.
static NSString *ExitLabel(NSDictionary *state, NSDictionary *lease, NSColor **color) {
    *color=NSColor.systemOrangeColor;
    if(![state[@"enabled"] isKindOfClass:NSNumber.class])return @"出口 检查中";
    if(![state[@"enabled"] boolValue]){*color=NSColor.systemGrayColor;return @"出口 已暂停";}
    if([lease[@"allowed"] isEqual:@YES] && [lease[@"valid_until_epoch"] isKindOfClass:NSNumber.class] &&
       [lease[@"valid_until_epoch"] doubleValue]<=NSDate.date.timeIntervalSince1970)return @"出口 授权过期";
    if(!LiveLease(lease))return @"出口 未授权";
    NSDictionary *verified=lease[@"verification"];
    if(![verified isKindOfClass:NSDictionary.class] || ![verified[@"http_socks_same_exit"] isEqual:@YES])return @"出口 待核验";
    NSString *code=verified[@"country"];
    if(!code && [verified[@"cloudflare_country"] isEqual:verified[@"country_is"]])
        code=verified[@"cloudflare_country"];
    if(![code isKindOfClass:NSString.class] || code.length!=2 ||
       [code rangeOfString:@"^[A-Z]{2}$" options:NSRegularExpressionSearch].location==NSNotFound)return @"出口 待核验";
    NSString *region=[[NSLocale localeWithLocaleIdentifier:@"zh-Hans"] localizedStringForCountryCode:code];
    *color=NSColor.systemGreenColor;
    return [@"出口 " stringByAppendingString:region.length?region:code];
}

@interface ExitBadge : NSView
@end
@implementation ExitBadge
- (NSView*)hitTest:(NSPoint)point { (void)point; return nil; }
@end

static BOOL BridgeAllowed(void) {
    // Relay can run for days inside one dispatch block. Drain each lease check
    // before polling again, including when validation returns early.
    @autoreleasepool {
        return CheckBridgeLease();
    }
}
static BOOL WriteAll(int fd, const void *p, size_t n) {
    while (n) { ssize_t k=write(fd,p,n); if(k<0 && errno==EINTR)continue; if(k<=0)return NO; p=(const char*)p+k;n-=k; } return YES;
}
static void Relay(int a,int b) {
    int fds[2]={a,b};char buf[2][65536];size_t used[2]={0,0};BOOL open[2]={YES,YES},shut[2]={NO,NO};
    for(int i=0;i<2;i++)fcntl(fds[i],F_SETFL,fcntl(fds[i],F_GETFL)|O_NONBLOCK);
    while(running && BridgeAllowed() && (open[0]||open[1]||used[0]||used[1])) {
        struct pollfd p[2];
        for(int i=0;i<2;i++) {
            short events=(open[i]&&used[i]<sizeof(buf[i])?POLLIN:0)|(used[1-i]?POLLOUT:0);
            p[i]=(struct pollfd){events?fds[i]:-1,events,0};
            if(!open[i]&&!used[i]&&!shut[i]){shutdown(fds[1-i],SHUT_WR);shut[i]=YES;}
        }
        int r=poll(p,2,1000);if(r<0&&errno==EINTR)continue;if(r<0)break;
        for(int i=0;i<2;i++) {
            if(used[1-i]&&(p[i].revents&POLLOUT)) {
                ssize_t n=write(fds[i],buf[1-i],used[1-i]);
                if(n>0){used[1-i]-=n;memmove(buf[1-i],buf[1-i]+n,used[1-i]);}
                else if(n<0&&errno!=EAGAIN&&errno!=EINTR)return;
            }
            if(open[i]&&used[i]<sizeof(buf[i])&&(p[i].revents&(POLLIN|POLLHUP|POLLERR))) {
                ssize_t n=read(fds[i],buf[i]+used[i],sizeof(buf[i])-used[i]);
                if(n>0)used[i]+=n;
                else if(n==0)open[i]=NO;
                else if(errno!=EAGAIN&&errno!=EINTR)return;
            }
        }
    }
}
@protocol WorkspaceEventRouting <NSObject>
- (NSEvent*)prepareWorkspaceEvent:(NSEvent*)event;
@end
@interface WorkspaceApplication:NSApplication
@property(weak) id<WorkspaceEventRouting> inputRouter;
@end
@implementation WorkspaceApplication
- (void)sendEvent:(NSEvent*)event {
    NSEvent *routed=self.inputRouter?[self.inputRouter prepareWorkspaceEvent:event]:event;
    if(routed)[super sendEvent:routed];
}
@end
@interface ConsoleHost:NSObject<NSApplicationDelegate,NSWindowDelegate,VZVirtualMachineDelegate,VZVirtioSocketListenerDelegate,WorkspaceEventRouting>
@property(strong) VZVirtualMachine *vm;
@property(strong) NSWindow *window;
@property(strong) VZVirtioSocketListener *listener;
@property(strong) VZDiskImageStorageDeviceAttachment *rootDisk;
@property(strong) NSPipe *maintIn;
@property(strong) NSPipe *maintOut;
@property(strong) NSMutableData *maintPending;
@property NSUInteger maintSeq;
@property BOOL maintenanceV2;
@property(strong) NSPipe *serialInput;
@property(strong) NSFileHandle *serialOutput;
@property(strong) dispatch_queue_t maintenanceQueue;
@property(strong) dispatch_queue_t inputQueue;
@property BOOL headless;
@property int controlFD;
@property int lockFD;
@property BOOL shuttingDown;
@property(strong) WorkspaceMachineView *machineView;
@property(strong) NSView *networkStatusBadge;
@property(strong) NSView *networkStatusDot;
@property(strong) NSTextField *networkStatusLabel;
@property(strong) NSTimer *networkStatusTimer;
@property(strong) NSMenu *wheelMenu;
@property(strong) WorkspacePanel *controls;
@property NSUInteger scrollEventCount;
@property NSUInteger trackpadEventCount;
@property NSUInteger mouseEventCount;
@property NSUInteger copyShortcutCount;
@property NSUInteger pasteShortcutCount;
@property NSUInteger pasteGeneration;
@property NSUInteger controlShortcutCount;
@property(strong) NSMutableIndexSet *commandShortcutKeys;
@property(strong) NSDictionary *lastScrollMetadata;
@property(strong) NSPipe *inputPortIn;
@property(strong) NSPipe *inputPortOut;
@property(strong) NSPipe *completionInput;
@property(strong) NSPipe *completionOutput;
@property(strong) WorkspaceAttention *attention;
@property BOOL guestInputReady;
@property NSUInteger inputSequence;
@property(strong) NSDictionary *lastInputAck;
@property double pendingScrollX;
@property double pendingScrollY;
@property NSPoint pendingScrollPosition;
@property(strong) NSTimer *scrollTimer;
@property(strong) id shortcutMonitor;
- (void)sendGuestShortcut:(NSString*)key shifted:(BOOL)shifted;
@end
@implementation ConsoleHost
- (void)startCompletionChannel {
    self.attention=[WorkspaceAttention new];
    self.attention.enabled=![[NSUserDefaults standardUserDefaults]boolForKey:@"WorkspaceMuteCompletion"];
    self.attention.show=^(BOOL pending){
        NSApp.dockTile.badgeLabel=pending?@"•":nil;
        if(pending)[NSApp requestUserAttention:NSInformationalRequest];
    };
    __weak ConsoleHost *weakHost=self;
    self.completionOutput.fileHandleForReading.readabilityHandler=^(NSFileHandle *handle){
        NSData *data=handle.availableData;
        if(!data.length){handle.readabilityHandler=nil;return;}
        if(!WorkspaceCompletionBytes(data))return;
        // Apply backpressure here so a flooding Guest cannot queue unlimited UI work.
        dispatch_sync(dispatch_get_main_queue(),^{
            ConsoleHost *host=weakHost;
            if(!host || host.headless || host.shuttingDown)return;
            [host.attention completedAt:NSProcessInfo.processInfo.systemUptime
                          inBackground:!NSApp.isActive
                             available:host.vm.state==VZVirtualMachineStateRunning && !IntegrationsLocked()];
        });
    };
}
- (void)toggleCompletion:(NSMenuItem *)item {
    self.attention.enabled=!self.attention.enabled;
    if(!self.attention.enabled)[self.attention clear];
    item.state=self.attention.enabled?NSControlStateValueOn:NSControlStateValueOff;
    [[NSUserDefaults standardUserDefaults]setBool:!self.attention.enabled forKey:@"WorkspaceMuteCompletion"];
}
- (void)sendInputPacket:(NSDictionary*)packet {
    if(!self.guestInputReady || IntegrationsLocked())return;
    NSData *epoch=IntegrationEpoch();
    NSMutableDictionary *message=[packet mutableCopy];message[@"seq"]=@(++self.inputSequence);
    NSData *data=[NSJSONSerialization dataWithJSONObject:message options:0 error:NULL];
    dispatch_async(self.inputQueue,^{
        if(IntegrationsLocked() || ![epoch isEqual:IntegrationEpoch()])return;
        int fd=self.inputPortIn.fileHandleForWriting.fileDescriptor;
        if(!WriteAll(fd,data.bytes,data.length)||!WriteAll(fd,"\n",1))
            dispatch_async(dispatch_get_main_queue(),^{self.guestInputReady=NO;});
    });
}
- (void)startInputChannel {
    __weak ConsoleHost *weakHost=self;
    NSMutableData *buffer=[NSMutableData data];
    self.inputPortOut.fileHandleForReading.readabilityHandler=^(NSFileHandle *handle){
        NSData *data=handle.availableData;if(!data.length){handle.readabilityHandler=nil;return;}
        @synchronized(buffer){
            [buffer appendData:data];if(buffer.length>32768){[buffer setLength:0];return;}
            for(;;){
                const char *bytes=buffer.bytes;const char *newline=memchr(bytes,'\n',buffer.length);
                if(!newline)break;NSUInteger length=(NSUInteger)(newline-bytes);
                NSData *line=[buffer subdataWithRange:NSMakeRange(0,length)];
                [buffer replaceBytesInRange:NSMakeRange(0,length+1) withBytes:NULL length:0];
                NSDictionary *ack=[NSJSONSerialization JSONObjectWithData:line options:0 error:NULL];
                if([ack isKindOfClass:NSDictionary.class])dispatch_async(dispatch_get_main_queue(),^{
                    ConsoleHost *host=weakHost;if(!host)return;
                    if([ack[@"ready"]boolValue]&&[ack[@"protocol"]isEqual:@1])host.guestInputReady=YES;
                    host.lastInputAck=ack;
                });
            }
        }
    };
    self.scrollTimer=[NSTimer timerWithTimeInterval:1.0/60 repeats:YES block:^(__unused NSTimer *timer){
        ConsoleHost *host=weakHost;if(!host||!host.guestInputReady)return;
        double x=host.pendingScrollX,y=host.pendingScrollY;if(x==0&&y==0)return;
        host.pendingScrollX=0;host.pendingScrollY=0;
        [host sendInputPacket:@{@"op":@"scroll",@"x":@(fmax(-4096,fmin(4096,x))),@"y":@(fmax(-4096,fmin(4096,y))),@"mx":@((int)host.pendingScrollPosition.x),@"my":@((int)host.pendingScrollPosition.y)}];
    }];
    [NSRunLoop.mainRunLoop addTimer:self.scrollTimer forMode:NSRunLoopCommonModes];
}
- (NSEvent*)prepareWorkspaceEvent:(NSEvent*)event {
    if(event.window!=self.window&&NSApp.keyWindow!=self.window)return event;
    if(event.type==NSEventTypeKeyDown || event.type==NSEventTypeLeftMouseDown ||
       event.type==NSEventTypeRightMouseDown || event.type==NSEventTypeOtherMouseDown)
        self.pasteGeneration++;
    if(event.type==NSEventTypeScrollWheel){
        self.scrollEventCount++;
        BOOL trackpad=WorkspaceIsTrackpadEvent(event);
        if(trackpad)self.trackpadEventCount++;else self.mouseEventCount++;
        NSPoint pixels=WorkspaceGuestScroll(event,self.machineView.wheelMultiplier,self.machineView.correctTrackpadDirection);
        self.lastScrollMetadata=@{@"precise":@(event.hasPreciseScrollingDeltas),@"trackpad":@(trackpad),@"phase":@(event.phase),@"momentum":@(event.momentumPhase),@"mos_marked":@(WorkspaceIsMosEvent(event)),@"source_pid":@(CGEventGetIntegerValueField(event.CGEvent,kCGEventSourceUnixProcessID)),@"mac_direction_inverted":@(event.isDirectionInvertedFromDevice),@"incoming_y":@(event.scrollingDeltaY),@"guest_pixels_y":@(pixels.y),@"private_channel":@(self.guestInputReady)};
        if(!self.guestInputReady || IntegrationsLocked())return event;
        NSPoint at=[self.machineView convertPoint:event.locationInWindow fromView:nil];
        NSSize size=self.machineView.bounds.size;double scale=fmin(size.width/1440.0,size.height/900.0);
        if(scale<=0)return nil;
        double gx=(at.x-(size.width-1440*scale)/2)/scale;
        double gy=900-(at.y-(size.height-900*scale)/2)/scale;
        if(gx<0||gy<0||gx>=1440||gy>=900)return nil;
        self.pendingScrollPosition=NSMakePoint(floor(gx),floor(gy));
        self.pendingScrollX=fmax(-8192,fmin(8192,self.pendingScrollX+pixels.x));
        self.pendingScrollY=fmax(-8192,fmin(8192,self.pendingScrollY+pixels.y));
        // Consume the native scroll: the VM must receive exactly one input path.
        return nil;
    }
    if(event.type==NSEventTypeFlagsChanged&&(event.keyCode==54||event.keyCode==55))return nil;
    if(event.type==NSEventTypeKeyUp&&[self.commandShortcutKeys containsIndex:event.keyCode]){
        [self.commandShortcutKeys removeIndex:event.keyCode];return nil;
    }
    if(event.type==NSEventTypeKeyDown&&(event.modifierFlags&NSEventModifierFlagCommand)&&
       !(event.modifierFlags&(NSEventModifierFlagControl|NSEventModifierFlagOption))){
        NSString *key=event.charactersIgnoringModifiers.lowercaseString;
        if(!(event.modifierFlags&NSEventModifierFlagShift)&&(event.keyCode==8||[key isEqual:@"c"])){
            [self.commandShortcutKeys addIndex:event.keyCode];
            [self copyGuestClipboard:nil];return nil;
        }
        if(!(event.modifierFlags&NSEventModifierFlagShift)&&(event.keyCode==9||[key isEqual:@"v"])){
            [self.commandShortcutKeys addIndex:event.keyCode];
            [self pasteGuestClipboard:nil];return nil;
        }
        NSString *controlKey=WorkspaceControlShortcutKey(event);
        if(controlKey){
            [self.commandShortcutKeys addIndex:event.keyCode];
            [self sendGuestShortcut:controlKey shifted:(event.modifierFlags&NSEventModifierFlagShift)!=0];return nil;
        }
    }
    return event;
}
- (void)inputNotice:(NSString*)message {
    NSAlert *alert=[NSAlert new];alert.messageText=@"Workspace 输入";alert.informativeText=message;
    [alert addButtonWithTitle:@"好"];[alert beginSheetModalForWindow:self.window completionHandler:nil];
}
- (void)runGuestInputCommand:(NSArray*)argv completion:(void (^)(NSDictionary*))completion {
    dispatch_async(self.inputQueue,^{@autoreleasepool{
        NSDictionary *result=nil;int fd=socket(AF_UNIX,SOCK_STREAM,0);struct sockaddr_un addr={0};addr.sun_family=AF_UNIX;
        NSString *path=[rootPath stringByAppendingPathComponent:@"control.sock"];strlcpy(addr.sun_path,path.fileSystemRepresentation,sizeof(addr.sun_path));
        struct timeval tv={50,0};setsockopt(fd,SOL_SOCKET,SO_RCVTIMEO,&tv,sizeof(tv));setsockopt(fd,SOL_SOCKET,SO_SNDTIMEO,&tv,sizeof(tv));
        if(connect(fd,(struct sockaddr*)&addr,sizeof(addr))==0){
            NSDictionary *request=@{@"op":@"guest",@"request":@{@"argv":argv,@"timeout":@8}};
            NSData *data=[NSJSONSerialization dataWithJSONObject:request options:0 error:NULL];
            if(WriteAll(fd,data.bytes,data.length)&&WriteAll(fd,"\n",1)){
                NSMutableData *reply=[NSMutableData data];char buffer[4096];
                while(reply.length<65536){ssize_t count=read(fd,buffer,sizeof(buffer));if(count<=0)break;[reply appendBytes:buffer length:count];if(memchr(buffer,'\n',count))break;}
                NSDictionary *outer=[NSJSONSerialization JSONObjectWithData:reply options:0 error:NULL];
                if([outer isKindOfClass:NSDictionary.class]&&[outer[@"exit_code"] isEqual:@0]){
                    NSString *stdoutText=[outer[@"stdout"] isKindOfClass:NSString.class]?outer[@"stdout"]:nil;
                    NSData *output=[stdoutText dataUsingEncoding:NSUTF8StringEncoding];
                    id parsed=output?[NSJSONSerialization JSONObjectWithData:output options:0 error:NULL]:nil;
                    result=[parsed isKindOfClass:NSDictionary.class]?parsed:nil;
                }
            }
        }
        close(fd);dispatch_async(dispatch_get_main_queue(),^{completion(result);});
    }});
}
#ifdef WORKSPACE_FILE_RECEIVER
#include "workspace-files.h"
#endif
- (BOOL)pasteAttachments {
    NSPasteboard *board=NSPasteboard.generalPasteboard;
    NSInteger revision=board.changeCount;
    BOOL files=[board.types containsObject:NSPasteboardTypeFileURL];
    if(!files && !HasImage(board))return NO;
    if(PrivatePasteboard(board)){
        AuditEvent(@"send",@"denied",@"sensitive");return YES;
    }
    NSArray *urls=files?[board readObjectsForClasses:@[NSURL.class]
        options:@{NSPasteboardURLReadingFileURLsOnlyKey:@YES}]:nil;
#ifdef WORKSPACE_FILE_RECEIVER
    // Only an explicit directory selection retains the old, confirmed save-to-Workspace flow.
    for(NSURL *url in urls){
        struct stat s;
        if(!lstat(url.fileSystemRepresentation,&s) && S_ISDIR(s.st_mode))
            return [self pasteSelectedFiles];
    }
#endif
    if(!self.controls.attachments || !self.guestInputReady){
        [self inputNotice:@"附件通道未就绪，请更新虚拟机剪贴板组件并重新开启双向共享。"];return YES;
    }
    NSData *png=files?nil:ClipboardPNG(board);
    if(board.changeCount!=revision || (files && !urls.count) || (!files && !png.length)){
        [self inputNotice:@"剪贴板已更改或格式不受支持，请重新复制。"];return YES;
    }
    WorkspacePaste *paste=[WorkspacePaste new];
    paste.identifier=NSUUID.UUID.UUIDString;
    paste.ticket=self.controls.session;
    paste.deadline=NSProcessInfo.processInfo.systemUptime+30;
    NSUInteger generation=self.pasteGeneration;
    __weak ConsoleHost *weakHost=self;
    paste.current=^BOOL{
        ConsoleHost *host=weakHost;
        return host && host.pasteGeneration==generation && host.window.isKeyWindow &&
            host.window.firstResponder==host.machineView && host.guestInputReady &&
            host.vm.state==VZVirtualMachineStateRunning && board.changeCount==revision;
    };
    paste.completion=^(BOOL success){
        ConsoleHost *host=weakHost;
        if(success)[host sendInputPacket:@{@"op":@"paste"}];
        else if(host.pasteGeneration==generation && host.window.isKeyWindow)
            [host inputNotice:@"附件未粘贴。请保持输入框选中，检查剪贴板连接后重试。"];
    };
    if(!paste.current())return YES;
    self.controls.change=revision;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0),^{@autoreleasepool{
        BOOL prepared=[paste prepareFiles:urls image:png];
        dispatch_async(dispatch_get_main_queue(),^{
            ConsoleHost *host=weakHost;
            if(!paste.current() || ![paste.ticket isEqual:host.controls.session] ||
               !ClipAllows(host.controls.activeMode,@"out"))return;
            if(!prepared){
                AuditEvent(@"send",@"denied",@"invalid");
                [host inputNotice:@"无法读取附件。请选取普通文件或图片，每批最多 200 个、共 32 MiB。"];return;
            }
            if(host.controls.paste){
                AuditEvent(@"send",@"denied",@"busy");paste.completion(NO);return;
            }
            host.controls.paste=paste;
            [host.controls tick];
        });
    }});
    return YES;
}
- (void)applicationDidBecomeActive:(NSNotification *)notification {
    (void)notification;
    [self.attention clear];
    if(self.controls.expired)[self.controls tick];
}
- (void)windowDidResignKey:(NSNotification *)notification { (void)notification; self.pasteGeneration++; }
// A paste can be the first event after a long menu tracking loop or a suspended VM.
// Wait only for that gesture. Never send Ctrl-V against stale Guest contents.
- (void)retryAttachment:(NSUInteger)generation revision:(NSInteger)revision
                  grant:(NSArray*)grant until:(NSTimeInterval)deadline {
    if(self.pasteGeneration!=generation || !self.window.isKeyWindow ||
       self.window.firstResponder!=self.machineView || self.vm.state!=VZVirtualMachineStateRunning ||
       !self.controls.valid || ![self.controls.stamp isEqual:grant] ||
       NSPasteboard.generalPasteboard.changeCount!=revision)return;
    if(NSProcessInfo.processInfo.systemUptime>=deadline){
        [self inputNotice:@"还未连接到虚拟机剪贴板，请查看面板中的剪贴板状态。"];return;
    }
    if(ClipAllows(self.controls.activeMode,@"out")){
        [self pasteAttachments];return;
    }
    __weak ConsoleHost *weakHost=self;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW,100*NSEC_PER_MSEC),dispatch_get_main_queue(),^{
        [weakHost retryAttachment:generation revision:revision grant:grant until:deadline];
    });
}
- (void)pasteGuestClipboard:(id)sender {
    if(self.vm.state!=VZVirtualMachineStateRunning)return;
    self.pasteShortcutCount++;
    self.controls.incoming=nil;
    self.pasteGeneration++;
    if(self.controls.paste)[self.controls finishPaste:NO];
    if(ClipAllows(self.controls.mode,@"out") && !ClipAllows(self.controls.activeMode,@"out")){
        [self.controls tick];
        if(!self.controls.valid)return;
        NSPasteboard *board=NSPasteboard.generalPasteboard;
        if([board.types containsObject:NSPasteboardTypeFileURL] || HasImage(board)){
            [self retryAttachment:self.pasteGeneration revision:board.changeCount grant:self.controls.stamp
                            until:NSProcessInfo.processInfo.systemUptime+5];
        }else{
            [self inputNotice:@"剪贴板正在重连，请在连接成功后重新复制并粘贴。"];
        }
        return;
    }
    if(ClipAllows(self.controls.activeMode,@"out") && [self pasteAttachments])return;
    if(self.guestInputReady){[self sendInputPacket:@{@"op":@"paste"}];return;}
    [self runGuestInputCommand:@[@"/usr/local/bin/workspace-input-bridge",@"paste"] completion:^(NSDictionary *result){
        if(![result[@"shortcut_sent"]boolValue])[self inputNotice:@"未能粘贴，请先点击虚拟机中的输入框并松开修饰键，再试一次。"];
    }];
}
- (void)copyGuestClipboard:(id)sender {
    if(self.vm.state!=VZVirtualMachineStateRunning)return;
    self.copyShortcutCount++;
    if(self.guestInputReady){
        __weak ConsoleHost *weakHost=self;
        NSUInteger generation=self.pasteGeneration;
        [self.controls requestFileCopy:^BOOL{
            ConsoleHost *host=weakHost;
            if(!host || host.pasteGeneration!=generation || !host.window.isKeyWindow ||
               !host.guestInputReady || host.vm.state!=VZVirtualMachineStateRunning)return NO;
            [host sendInputPacket:@{@"op":@"copy"}];
            return YES;
        }];
        return;
    }
    [self runGuestInputCommand:@[@"/usr/local/bin/workspace-input-bridge",@"copy"] completion:^(NSDictionary *result){
        if(![result[@"shortcut_sent"]boolValue])[self inputNotice:@"未能复制，请先在虚拟机中选中文本、图片或文件，再试一次。"];
    }];
}
- (void)sendGuestShortcut:(NSString*)key shifted:(BOOL)shifted {
    if(self.vm.state!=VZVirtualMachineStateRunning)return;
    if(!self.guestInputReady){[self inputNotice:@"输入通道尚未就绪，请稍后再试。请暂用虚拟机内的 Ctrl 快捷键。"];return;}
    self.controlShortcutCount++;
    [self sendInputPacket:@{@"op":@"shortcut",@"key":key,@"shifted":@(shifted)}];
}
- (void)moveGuestCaret:(NSInteger)move completion:(void (^)(void))completion {
    if(!move||self.vm.state!=VZVirtualMachineStateRunning){if(completion)completion();return;}
    NSString *direction=move<0?@"left":@"right";
    NSString *times=[NSString stringWithFormat:@"%ld",(long)(move<0?-move:move)];
    [self runGuestInputCommand:@[@"/usr/local/bin/workspace-input-bridge",@"arrow",direction,times] completion:^(__unused NSDictionary *result){
        if(completion)completion();
    }];
}
- (void)commitGuestText:(NSString*)text completion:(void (^)(BOOL))completion {
    if(self.vm.state!=VZVirtualMachineStateRunning){if(completion)completion(NO);return;}
    NSData *data=[text dataUsingEncoding:NSUTF8StringEncoding];
    if(!data.length||data.length>16384){[self inputNotice:@"本次输入过长，请使用复制粘贴。"];if(completion)completion(NO);return;}
    [self runGuestInputCommand:@[@"/usr/local/bin/workspace-input-bridge",@"text",[data base64EncodedStringWithOptions:0]] completion:^(NSDictionary *result){
        BOOL committed=[result[@"text_committed"]boolValue];
        if(!result)[self inputNotice:@"输入通道没有返回结果，请再试一次。"];
        else if(!committed)[self inputNotice:@"文字未能输入，请保持目标输入框的焦点并松开修饰键后重试。"];
        if(completion)completion(committed);
    }];
}
- (void)toggleTrackpadDirection:(NSMenuItem*)item {
    self.machineView.correctTrackpadDirection=!self.machineView.correctTrackpadDirection;
    [[NSUserDefaults standardUserDefaults]setBool:self.machineView.correctTrackpadDirection forKey:@"WorkspaceCorrectTrackpadDirection"];
    item.state=self.machineView.correctTrackpadDirection?NSControlStateValueOn:NSControlStateValueOff;
}
- (void)openInputCheck:(id)sender {
    if(self.vm.state!=VZVirtualMachineStateRunning)return;
    [self runGuestInputCommand:@[@"/usr/local/bin/workspace-open",@"input-check"] completion:^(NSDictionary *result){
        if(![result[@"opened"]boolValue])[self inputNotice:@"未能打开输入检查页，请稍后重试。"];
    }];
}
- (void)restoreKeypad:(id)sender {
    [self runGuestInputCommand:@[@"/usr/local/bin/workspace-input-setup"] completion:^(NSDictionary *result){
        [self inputNotice:[result[@"numlock_enabled"]boolValue]?@"虚拟机数字小键盘已开启。":@"未能恢复数字小键盘，请稍后重试。"];
    }];
}
- (void)changeWheelSpeed:(NSMenuItem*)item {
    double value=item.tag;if(value<1||value>8)return;
    self.machineView.wheelMultiplier=value;[[NSUserDefaults standardUserDefaults]setDouble:value forKey:@"WorkspaceWheelMultiplier"];
    for(NSMenuItem *choice in self.wheelMenu.itemArray)choice.state=choice==item?NSControlStateValueOn:NSControlStateValueOff;
}
- (BOOL)validateMenuItem:(NSMenuItem*)item {
    if(item.action==@selector(pasteGuestClipboard:)||item.action==@selector(copyGuestClipboard:))return self.vm.state==VZVirtualMachineStateRunning;
    return YES;
}
- (NSDictionary*)jsonFile:(NSString*)path {
    NSData *data=[NSData dataWithContentsOfFile:path];
    id obj=data?[NSJSONSerialization JSONObjectWithData:data options:0 error:NULL]:nil;
    return [obj isKindOfClass:NSDictionary.class]?obj:nil;
}
- (void)installNetworkStatus {
    if(self.headless||self.networkStatusBadge)return;
    NSView *content=self.window.contentView;
    NSView *badge=[[ExitBadge alloc]initWithFrame:NSMakeRect(12, NSHeight(content.bounds)-40, 220, 28)];
    badge.wantsLayer=YES;
    badge.layer.backgroundColor=[NSColor colorWithWhite:0 alpha:0.72].CGColor;
    badge.layer.cornerRadius=14;
    badge.autoresizingMask=NSViewMinYMargin|NSViewMaxXMargin;
    NSView *dot=[[NSView alloc]initWithFrame:NSMakeRect(10, 9, 10, 10)];
    dot.wantsLayer=YES;dot.layer.cornerRadius=5;dot.layer.backgroundColor=NSColor.systemYellowColor.CGColor;
    NSTextField *label=[NSTextField labelWithString:@"出口 检查中"];
    label.frame=NSMakeRect(26, 5, 180, 18);
    label.textColor=NSColor.whiteColor;
    label.font=[NSFont systemFontOfSize:12 weight:NSFontWeightSemibold];
    label.lineBreakMode=NSLineBreakByTruncatingTail;
    [badge addSubview:dot];[badge addSubview:label];
    [content addSubview:badge positioned:NSWindowAbove relativeTo:nil];
    self.networkStatusBadge=badge;self.networkStatusDot=dot;self.networkStatusLabel=label;
    self.networkStatusTimer=[NSTimer scheduledTimerWithTimeInterval:2 target:self selector:@selector(refreshNetworkStatus) userInfo:nil repeats:YES];
    [self refreshNetworkStatus];
}
- (void)refreshNetworkStatus {
    if(!self.networkStatusLabel)return;
    NSString *base=[rootPath stringByDeletingLastPathComponent];
    NSDictionary *state=[self jsonFile:[base stringByAppendingPathComponent:@"state.json"]];
    NSDictionary *lease=[self jsonFile:[rootPath stringByAppendingPathComponent:@"bridge-lease.json"]];
    NSColor *color;
    NSString *text=ExitLabel(state,lease,&color);
    self.networkStatusLabel.stringValue=text;
    [self.networkStatusLabel sizeToFit];
    NSRect labelFrame=self.networkStatusLabel.frame;labelFrame.origin=NSMakePoint(26, 5);labelFrame.size.height=18;
    CGFloat maxWidth=MIN(420, MAX(108, NSWidth(labelFrame)));
    labelFrame.size.width=maxWidth;self.networkStatusLabel.frame=labelFrame;
    NSRect badge=self.networkStatusBadge.frame;
    badge.size.width=maxWidth+36;badge.size.height=28;
    badge.origin=NSMakePoint(12, NSHeight(self.window.contentView.bounds)-40);
    self.networkStatusBadge.frame=badge;
    self.networkStatusDot.layer.backgroundColor=color.CGColor;
}
- (void)changeChannel:(NSMenuItem*)item {
    NSString *action=item.tag==1?@"pause":@"resume";
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY,0),^{
        NSTask *task=[NSTask new];task.executableURL=[NSURL fileURLWithPath:@"/usr/bin/python3"];
        task.arguments=@[@"-I",[rootPath stringByAppendingPathComponent:@"vm-manager.py"],action];
        NSPipe *output=[NSPipe pipe];task.standardOutput=output;task.standardError=output;
        NSError *error=nil;BOOL launched=[task launchAndReturnError:&error];
        NSData *data=launched?[output.fileHandleForReading readDataToEndOfFile]:nil;
        if(launched)[task waitUntilExit];
        NSDictionary *result=data?[NSJSONSerialization JSONObjectWithData:data options:0 error:NULL]:nil;
        NSString *message=!launched?error.localizedDescription:task.terminationStatus!=0?(result[@"error"]?:@"通道操作失败，保持离线。"):[action isEqual:@"pause"]?@"Workspace 全部组件已离线。日常网络照常使用。":@"指定出口已核验，Workspace 全部组件已恢复联网。";
        dispatch_async(dispatch_get_main_queue(),^{[self refreshNetworkStatus];NSAlert *alert=[NSAlert new];alert.messageText=@"Workspace 联网开关";alert.informativeText=message;[alert addButtonWithTitle:@"好"];[alert beginSheetModalForWindow:self.window completionHandler:nil];});
    });
}
- (BOOL)listener:(VZVirtioSocketListener*)listener shouldAcceptNewConnection:(VZVirtioSocketConnection*)connection fromSocketDevice:(VZVirtioSocketDevice*)device {
    if(connection.destinationPort!=18791 || !BridgeAllowed())return NO;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY,0), ^{
        @autoreleasepool {
            int remote=socket(AF_INET,SOCK_STREAM,0);int one=1;setsockopt(remote,SOL_SOCKET,SO_NOSIGPIPE,&one,sizeof(one));
            struct sockaddr_in addr={0};addr.sin_len=sizeof(addr);addr.sin_family=AF_INET;addr.sin_port=htons(18792);inet_pton(AF_INET,"127.0.0.1",&addr.sin_addr);
            if(connect(remote,(struct sockaddr*)&addr,sizeof(addr))==0)Relay(connection.fileDescriptor,remote);
            close(remote);dispatch_async(dispatch_get_main_queue(),^{[connection close];});
        }
    });return YES;
}
- (void)reply:(NSDictionary*)obj fd:(int)fd {NSData *d=[NSJSONSerialization dataWithJSONObject:obj options:0 error:NULL];WriteAll(fd,d.bytes,d.length);WriteAll(fd,"\n",1);close(fd);}
- (void)handleControl:(int)fd data:(NSData*)data {
    NSDictionary *r=[NSJSONSerialization JSONObjectWithData:data options:0 error:NULL];
    if(![r isKindOfClass:NSDictionary.class]){[self reply:@{@"error":@"Invalid request"} fd:fd];return;}
    NSString *op=r[@"op"];
    if([op isEqual:@"status"]){[self reply:@{@"state":@(self.vm.state),@"network_devices":@(self.vm.networkDevices.count),@"shared_directories":@(self.vm.directorySharingDevices.count),@"transport":@"Virtio socket -> dedicated IPv4 gateway",@"socket_devices":@(self.vm.socketDevices.count),@"disk_caching_mode":@(self.rootDisk.cachingMode),@"disk_sync_mode":@(self.rootDisk.synchronizationMode),@"proxy_task_running":@(self.listener!=nil),@"memory_gib":@6,@"cpu_count":@4,@"input_version":@7,@"common_command_shortcuts":@YES,@"scroll_position_forwarding":@YES,@"private_input_channel_ready":@(self.guestInputReady),@"separate_input_responder":@(self.window.firstResponder==self.machineView),@"display_is_first_responder":@(self.window.firstResponder==self.machineView.displayView),@"last_input_ack":self.lastInputAck?:@{},@"application_event_router":@([NSApp isKindOfClass:WorkspaceApplication.class]),@"input_events":@{@"scroll":@(self.scrollEventCount),@"trackpad":@(self.trackpadEventCount),@"mouse":@(self.mouseEventCount),@"command_copy":@(self.copyShortcutCount),@"command_paste":@(self.pasteShortcutCount),@"command_control":@(self.controlShortcutCount),@"last_scroll":self.lastScrollMetadata?:@{}},@"host_input_method":@YES,@"copy_paste_shortcuts":@YES,@"trackpad_direction_correction":@(self.machineView.correctTrackpadDirection),@"completion_version":@1,@"completion_enabled":@(self.attention.enabled),@"completion_pending":@(self.attention.pending),@"control_version":@2,@"panel_ready":(self.controls.panel!=nil?@YES:@NO),@"startup_ready":(self.controls.pendingStartup>0 && !self.headless && !self.shuttingDown?@YES:@NO),@"lease_live":@(BridgeAllowed()),@"automatic_clipboard_sharing":@(![self.controls.activeMode isEqual:@"off"]),@"clipboard_mode":self.controls.activeMode,@"attachment_version":@(self.controls.attachments?1:0),@"file_copy_version":@(self.controls.fileCopy?1:0),@"clipboard_reconnecting":@(self.controls.handshakeUntil>0 && self.controls.valid),@"wheel_multiplier":@(self.machineView.wheelMultiplier)} fd:fd];}
    else if([op isEqual:@"input-settings"]){
        NSNumber *gain=r[@"wheel_multiplier"],*correct=r[@"trackpad_direction_correction"];
        if((gain&&(![gain isKindOfClass:NSNumber.class]||![@[@1,@2,@4,@8]containsObject:gain]))||
           (correct&&CFGetTypeID((__bridge CFTypeRef)correct)!=CFBooleanGetTypeID())){
            [self reply:@{@"error":@"Invalid input setting"} fd:fd];return;
        }
        if(gain){self.machineView.wheelMultiplier=gain.doubleValue;[[NSUserDefaults standardUserDefaults]setDouble:gain.doubleValue forKey:@"WorkspaceWheelMultiplier"];for(NSMenuItem *item in self.wheelMenu.itemArray)item.state=item.tag==gain.intValue?NSControlStateValueOn:NSControlStateValueOff;}
        if(correct){self.machineView.correctTrackpadDirection=correct.boolValue;[[NSUserDefaults standardUserDefaults]setBool:correct.boolValue forKey:@"WorkspaceCorrectTrackpadDirection"];}
        [self reply:@{@"wheel_multiplier":@(self.machineView.wheelMultiplier),@"trackpad_direction_correction":@(self.machineView.correctTrackpadDirection)} fd:fd];
    }
    else if([op isEqual:@"stop"]){self.shuttingDown=YES;NSError *e=nil;BOOL ok=[self.vm requestStopWithError:&e];[self reply:@{@"requested":@(ok),@"error":e.localizedDescription?:@""} fd:fd];}

    else if([op isEqual:@"show"]){[self.window orderFront:nil];[self reply:@{@"shown":@YES} fd:fd];}
    else if([op isEqual:@"guest"]){
        NSDictionary *request=r[@"request"]?:@{};
        NSData *epoch=IntegrationEpoch();
        if(IntegrationsLocked()){
            AuditEvent(@"maintenance",@"denied",@"locked");
            [self reply:@{@"error":@"Locked"} fd:fd];return;
        }
        dispatch_async(self.maintenanceQueue,^{@autoreleasepool{
            double timeout=MIN(MAX([request[@"timeout"] doubleValue],30),1200)+15;
            if(IntegrationsLocked() || ![epoch isEqual:IntegrationEpoch()]){
                [self reply:@{@"error":@"Revoked"} fd:fd];return;
            }
            NSDictionary *reply=nil;
            if(!self.maintenanceV2){
                NSDictionary *hello=[self maintExchange:@{@"hello":@YES} timeout:timeout];
                self.maintenanceV2=[hello[@"hello"]isEqual:@YES] && [hello[@"protocol"]isEqual:@2];
            }
            if(!self.maintenanceV2 || (request[@"protocol"] && ![request[@"protocol"]isEqual:@2]))
                reply=@{@"error":@"Incompatible Guest. Upgrade maintenance with previous host."};
            else if(!IntegrationsLocked() && [epoch isEqual:IntegrationEpoch()])
                reply=[self maintExchange:request timeout:timeout];
            if(IntegrationsLocked() || ![epoch isEqual:IntegrationEpoch()])reply=@{@"error":@"Revoked"};
            if(!reply)reply=@{@"error":@"Guest maintenance timed out; guest may still be booting"};
            if(!request[@"host_epoch"]){
                BOOL ok=[request[@"hello"]isEqual:@YES]?[reply[@"hello"]isEqual:@YES]:[reply[@"exit_code"]isEqual:@0];
                AuditEvent(@"maintenance",ok?@"ok":@"failed",ok?@"none":@"unavailable");
            }
            NSMutableData *payload=[[NSJSONSerialization dataWithJSONObject:reply options:0 error:NULL] mutableCopy]?:[NSMutableData data];
            [payload appendBytes:"\n" length:1];
            WriteAll(fd,payload.bytes,payload.length);close(fd);
        }});
    }else [self reply:@{@"error":@"Unknown operation"} fd:fd];
}
- (NSRange)maintNewline {
    if(!self.maintPending.length)return NSMakeRange(NSNotFound,0);
    return [self.maintPending rangeOfData:[NSData dataWithBytes:"\n" length:1] options:0 range:NSMakeRange(0,self.maintPending.length)];
}
- (BOOL)maintFillUntil:(NSDate*)deadline {
    int fd=self.maintOut.fileHandleForReading.fileDescriptor;
    while(running&&deadline.timeIntervalSinceNow>0&&self.maintPending.length<3*1024*1024){
        if([self maintNewline].location!=NSNotFound)return YES;
        int waitMs=(int)MIN(1000,MAX(1,deadline.timeIntervalSinceNow*1000));
        struct pollfd p={fd,POLLIN,0};int status=poll(&p,1,waitMs);
        if(status<0&&errno==EINTR)continue;if(status<0)return NO;if(status==0)continue;
        if(p.revents&(POLLIN|POLLHUP)){
            char buffer[32768];ssize_t n=read(fd,buffer,sizeof(buffer));
            if(n<0&&errno==EINTR)continue;if(n<=0)return NO;
            if(!self.maintPending)self.maintPending=[NSMutableData data];
            [self.maintPending appendBytes:buffer length:(NSUInteger)n];
        }
    }
    return [self maintNewline].location!=NSNotFound;
}
- (NSData*)maintTakeLine {
    NSRange nl=[self maintNewline];
    if(nl.location==NSNotFound)return nil;
    NSData *line=[self.maintPending subdataWithRange:NSMakeRange(0,nl.location)];
    [self.maintPending replaceBytesInRange:NSMakeRange(0,nl.location+1) withBytes:NULL length:0];
    return line;
}
- (void)drainMaintStale {
    if(!self.maintPending)self.maintPending=[NSMutableData data];
    int fd=self.maintOut.fileHandleForReading.fileDescriptor;
    while(running&&self.maintPending.length<3*1024*1024){
        while([self maintNewline].location!=NSNotFound)[self maintTakeLine];
        struct pollfd p={fd,POLLIN,0};int status=poll(&p,1,0);
        if(status<=0)break;
        if(!(p.revents&(POLLIN|POLLHUP)))break;
        char buffer[32768];ssize_t n=read(fd,buffer,sizeof(buffer));
        if(n<=0)break;
        [self.maintPending appendBytes:buffer length:(NSUInteger)n];
    }
    // An incomplete old line can never be a reply to the next request.
    [self.maintPending setLength:0];
}
- (NSDictionary*)maintReadReply:(NSNumber*)seq until:(NSDate*)deadline {
    while(running&&deadline.timeIntervalSinceNow>0){
        if(![self maintFillUntil:deadline])return nil;
        NSData *line=[self maintTakeLine];
        NSDictionary *reply=line.length?[NSJSONSerialization JSONObjectWithData:line options:0 error:NULL]:nil;
        if(![reply isKindOfClass:NSDictionary.class])continue;
        if([reply[@"id"] isEqual:seq])return reply;
    }
    return nil;
}
- (NSDictionary*)maintExchange:(NSDictionary*)request timeout:(NSTimeInterval)timeout {
    if(!self.maintPending)self.maintPending=[NSMutableData data];
    [self drainMaintStale];
    self.maintSeq+=1;NSNumber *seq=@(self.maintSeq);
    NSMutableDictionary *body=[request isKindOfClass:NSDictionary.class]?[request mutableCopy]:[NSMutableDictionary dictionary];
    body[@"id"]=seq;body[@"protocol"]=@2;
    NSData *payload=[NSJSONSerialization dataWithJSONObject:body options:0 error:NULL];
    int inFd=self.maintIn.fileHandleForWriting.fileDescriptor;
    if(!payload||!WriteAll(inFd,payload.bytes,payload.length)||!WriteAll(inFd,"\n",1))return nil;
    NSDictionary *reply=[self maintReadReply:seq until:[NSDate dateWithTimeIntervalSinceNow:timeout]];
    if(![reply[@"protocol"]isEqual:@2]){
        self.maintenanceV2=NO;
        if(reply)return @{@"error":@"Incompatible Guest. Upgrade maintenance with previous host."};
    }
    if(reply)return reply;
    // Ignore late replies by ID in the next exchange, without blocking the queue.
    return nil;
}
- (void)startControl {
    NSString *path=[rootPath stringByAppendingPathComponent:@"control.sock"];unlink(path.fileSystemRepresentation);int fd=socket(AF_UNIX,SOCK_STREAM,0);self.controlFD=fd;
    struct sockaddr_un a={0};a.sun_family=AF_UNIX;strlcpy(a.sun_path,path.fileSystemRepresentation,sizeof(a.sun_path));
    if(bind(fd,(struct sockaddr*)&a,sizeof(a))||listen(fd,8)){Log(@"Control socket failed");exit(2);}chmod(a.sun_path,0600);
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY,0),^{while(running){int c=accept(fd,NULL,NULL);if(c<0){if(errno==EINTR)continue;break;}
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY,0),^{@autoreleasepool{
            uid_t uid;gid_t gid;if(getpeereid(c,&uid,&gid)||uid!=getuid()){close(c);return;}
            struct timeval tv={15,0};setsockopt(c,SOL_SOCKET,SO_RCVTIMEO,&tv,sizeof(tv));int one=1;setsockopt(c,SOL_SOCKET,SO_NOSIGPIPE,&one,sizeof(one));
            NSMutableData *d=[NSMutableData data];char b;while(d.length<1048576&&read(c,&b,1)==1){if(b=='\n')break;[d appendBytes:&b length:1];}
            dispatch_async(dispatch_get_main_queue(),^{[self handleControl:c data:d];});
        }});
    }});
}
- (VZVirtioConsolePortConfiguration*)port:(NSString*)name input:(NSPipe*)input output:(NSPipe*)output {
    VZVirtioConsolePortConfiguration *port=[[VZVirtioConsolePortConfiguration alloc]init];port.name=name;port.isConsole=NO;
    port.attachment=[[VZFileHandleSerialPortAttachment alloc]initWithFileHandleForReading:input.fileHandleForReading fileHandleForWriting:output.fileHandleForWriting];return port;
}
- (void)scheduleClockCheck:(NSTimeInterval)delay {
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW,(int64_t)(delay*NSEC_PER_SEC)),self.maintenanceQueue,^{
        if(!running || self.shuttingDown)return;
        BOOL ok=NO;
        if(!IntegrationsLocked()){
            NSDictionary *reply=[self maintExchange:@{@"host_epoch":@(NSDate.date.timeIntervalSince1970)} timeout:5];
            ok=[reply[@"clock_set"]isEqual:@YES];
            if(ok && !self.headless)dispatch_async(dispatch_get_main_queue(),^{
                if(!self.shuttingDown && self.vm.state==VZVirtualMachineStateRunning)
                    [self.controls startSharing];
            });
        }
        [self scheduleClockCheck:ok?600:3];
    });
}
- (void)applicationDidFinishLaunching:(NSNotification*)note {
    ((WorkspaceApplication*)NSApp).inputRouter=self;
    self.commandShortcutKeys=[NSMutableIndexSet new];
    [[NSUserDefaults standardUserDefaults]registerDefaults:@{@"WorkspaceWheelMultiplier":@1,@"WorkspaceCorrectTrackpadDirection":@YES}];
    NSUserDefaults *inputDefaults=NSUserDefaults.standardUserDefaults;
    if([inputDefaults integerForKey:@"WorkspaceInputRouterVersion"]<1){
        [inputDefaults setBool:YES forKey:@"WorkspaceCorrectTrackpadDirection"];
        if([inputDefaults doubleForKey:@"WorkspaceWheelMultiplier"]<1||[inputDefaults doubleForKey:@"WorkspaceWheelMultiplier"]>8)[inputDefaults setDouble:2 forKey:@"WorkspaceWheelMultiplier"];
        [inputDefaults setInteger:1 forKey:@"WorkspaceInputRouterVersion"];
    }
    self.inputQueue=dispatch_queue_create("org.workspacevm.input",DISPATCH_QUEUE_SERIAL);
    self.lockFD=open([[rootPath stringByAppendingPathComponent:@"vm.lock"]fileSystemRepresentation],O_CREAT|O_RDWR,0600);
    if(flock(self.lockFD,LOCK_EX|LOCK_NB)!=0){Log(@"VM already running");exit(1);}
    VZVirtualMachineConfiguration *cfg=[VZVirtualMachineConfiguration new];
    VZLinuxBootLoader *boot=[[VZLinuxBootLoader alloc]initWithKernelURL:[NSURL fileURLWithPath:[rootPath stringByAppendingPathComponent:@"images/kernel"]]];
    BOOL installed=[[NSFileManager defaultManager]fileExistsAtPath:[rootPath stringByAppendingPathComponent:@"os-installed.json"]];
    boot.initialRamdiskURL=[NSURL fileURLWithPath:[rootPath stringByAppendingPathComponent:installed?@"images/initrd":@"images/installer-initrd"]];
    boot.commandLine=@"root=/dev/vda rw console=hvc0 net.ifnames=0 ds=nocloud";
    cfg.bootLoader=boot;cfg.platform=[[VZGenericPlatformConfiguration alloc]init];cfg.CPUCount=4;cfg.memorySize=6ULL*1024*1024*1024;
    cfg.networkDevices=@[];cfg.socketDevices=@[[[VZVirtioSocketDeviceConfiguration alloc]init]];cfg.directorySharingDevices=@[];cfg.entropyDevices=@[[[VZVirtioEntropyDeviceConfiguration alloc]init]];
    NSMutableArray *disks=[NSMutableArray array];NSError *error=nil;
    BOOL provisioned=[[NSFileManager defaultManager]fileExistsAtPath:[rootPath stringByAppendingPathComponent:@"browser-provisioned.json"]];
    NSArray *diskNames=provisioned?@[@"images/root.raw"]:@[@"images/root.raw",@"seed.iso"];
    for(NSString *name in diskNames){
        VZDiskImageStorageDeviceAttachment *a=[[VZDiskImageStorageDeviceAttachment alloc]initWithURL:[NSURL fileURLWithPath:[rootPath stringByAppendingPathComponent:name]] readOnly:[name isEqual:@"seed.iso"] cachingMode:VZDiskImageCachingModeCached synchronizationMode:VZDiskImageSynchronizationModeFull error:&error];
        if(!a){Log(error.localizedDescription);exit(2);}if([name isEqual:@"images/root.raw"])self.rootDisk=a;[disks addObject:[[VZVirtioBlockDeviceConfiguration alloc]initWithAttachment:a]];
    }cfg.storageDevices=disks;
    self.serialInput=[NSPipe pipe];NSString *log=[rootPath stringByAppendingPathComponent:@"logs/serial.log"];
    [[NSFileManager defaultManager]createFileAtPath:log contents:nil attributes:@{NSFilePosixPermissions:@0600}];self.serialOutput=[NSFileHandle fileHandleForWritingAtPath:log];
    VZVirtioConsoleDeviceSerialPortConfiguration *serial=[[VZVirtioConsoleDeviceSerialPortConfiguration alloc]init];serial.attachment=[[VZFileHandleSerialPortAttachment alloc]initWithFileHandleForReading:self.serialInput.fileHandleForReading fileHandleForWriting:self.serialOutput];cfg.serialPorts=@[serial];
    self.maintIn=[NSPipe pipe];self.maintOut=[NSPipe pipe];
    VZVirtioConsoleDeviceConfiguration *console=[[VZVirtioConsoleDeviceConfiguration alloc]init];
    console.ports[0]=[self port:@"workspace.maint" input:self.maintIn output:self.maintOut];
    self.controls=[WorkspacePanel new];
    if(!self.headless && installed && provisioned &&
       [NSFileManager.defaultManager fileExistsAtPath:[rootPath stringByAppendingPathComponent:@"ready.json"]])
        [self.controls armStartup];
    console.ports[1]=[self port:@"org.workspacevm.clipboard.v2" input:self.controls.tx output:self.controls.rx];
    self.inputPortIn=[NSPipe pipe];self.inputPortOut=[NSPipe pipe];
    console.ports[2]=[self port:@"org.workspacevm.input" input:self.inputPortIn output:self.inputPortOut];
    self.completionInput=[NSPipe pipe];self.completionOutput=[NSPipe pipe];
    console.ports[3]=[self port:@"org.workspacevm.completion.v1" input:self.completionInput output:self.completionOutput];
    [self startCompletionChannel];
    cfg.consoleDevices=@[console];
    [self startInputChannel];
    VZVirtioGraphicsDeviceConfiguration *gfx=[[VZVirtioGraphicsDeviceConfiguration alloc]init];gfx.scanouts=@[[[VZVirtioGraphicsScanoutConfiguration alloc]initWithWidthInPixels:1440 heightInPixels:900]];cfg.graphicsDevices=@[gfx];
    cfg.keyboards=@[[[VZUSBKeyboardConfiguration alloc]init]];cfg.pointingDevices=@[[[VZUSBScreenCoordinatePointingDeviceConfiguration alloc]init]];
    if(![cfg validateWithError:&error]){Log(error.localizedDescription);exit(2);}
    self.maintenanceQueue=dispatch_queue_create("org.workspacevm.maintenance",DISPATCH_QUEUE_SERIAL);
    self.vm=[[VZVirtualMachine alloc]initWithConfiguration:cfg];self.vm.delegate=self;
    if(!self.headless)[self.controls start];
    self.listener=[VZVirtioSocketListener new];self.listener.delegate=self;
    [(VZVirtioSocketDevice*)self.vm.socketDevices.firstObject setSocketListener:self.listener forPort:18791];
    self.window=[[NSWindow alloc]initWithContentRect:NSMakeRect(60,60,1152,720) styleMask:(NSWindowStyleMaskTitled|NSWindowStyleMaskClosable|NSWindowStyleMaskMiniaturizable|NSWindowStyleMaskResizable) backing:NSBackingStoreBuffered defer:NO];self.window.title=[NSBundle.mainBundle objectForInfoDictionaryKey:@"CFBundleDisplayName"]?:@"Workspace VM";self.window.delegate=self;self.window.acceptsMouseMovedEvents=YES;
    WorkspaceMachineView *view=[[WorkspaceMachineView alloc]initWithFrame:self.window.contentView.bounds];self.machineView=view;view.wheelMultiplier=[[NSUserDefaults standardUserDefaults]doubleForKey:@"WorkspaceWheelMultiplier"];if(view.wheelMultiplier<1||view.wheelMultiplier>8)view.wheelMultiplier=2;view.correctTrackpadDirection=[[NSUserDefaults standardUserDefaults]boolForKey:@"WorkspaceCorrectTrackpadDirection"];__weak ConsoleHost *weakHost=self;view.commitTextHandler=^(NSString *text, void (^done)(BOOL)){[weakHost commitGuestText:text completion:done];};
    view.caretMoveHandler=^(NSInteger move, void (^done)(void)){[weakHost moveGuestCaret:move completion:done];};view.copyHandler=^{[weakHost copyGuestClipboard:nil];};view.pasteHandler=^{[weakHost pasteGuestClipboard:nil];};view.controlShortcutHandler=^(NSString *key,BOOL shifted){[weakHost sendGuestShortcut:key shifted:shifted];};view.autoresizingMask=NSViewWidthSizable|NSViewHeightSizable;view.virtualMachine=self.vm;view.capturesSystemKeys=NO;self.window.contentView=view;[self.window makeFirstResponder:view];
    self.controls.guestWindow=self.window;
    [self installNetworkStatus];
    NSMenu *bar=[NSMenu new];NSMenuItem *menuItem=[NSMenuItem new];[bar addItem:menuItem];NSMenu *appMenu=[NSMenu new];
    NSMenuItem *panel=[appMenu addItemWithTitle:@"SSH 与双向剪贴板…" action:@selector(show:) keyEquivalent:@""];panel.target=self.controls;
    NSMenuItem *completion=[appMenu addItemWithTitle:@"Claude 任务完成时提醒我" action:@selector(toggleCompletion:) keyEquivalent:@""];
    completion.target=self;completion.state=self.attention.enabled?NSControlStateValueOn:NSControlStateValueOff;
    [appMenu addItem:NSMenuItem.separatorItem];
    NSMenuItem *pause=[appMenu addItemWithTitle:@"暂停 Workspace 联网" action:@selector(changeChannel:) keyEquivalent:@""];pause.tag=1;pause.target=self;
    NSMenuItem *resume=[appMenu addItemWithTitle:@"恢复 Workspace 专用联网" action:@selector(changeChannel:) keyEquivalent:@""];resume.tag=2;resume.target=self;
    [appMenu addItem:NSMenuItem.separatorItem];[appMenu addItemWithTitle:@"退出 Workspace Browser" action:@selector(terminate:) keyEquivalent:@"q"];menuItem.submenu=appMenu;NSApp.mainMenu=bar;
    NSMenuItem *editItem=[[NSMenuItem alloc]initWithTitle:@"编辑" action:NULL keyEquivalent:@""];[bar addItem:editItem];NSMenu *editMenu=[[NSMenu alloc]initWithTitle:@"编辑"];editItem.submenu=editMenu;
    NSMenuItem *nativeUndo=[editMenu addItemWithTitle:@"撤销" action:@selector(undo:) keyEquivalent:@"z"];nativeUndo.target=view;
    NSMenuItem *nativeRedo=[editMenu addItemWithTitle:@"重做" action:@selector(redo:) keyEquivalent:@"z"];nativeRedo.target=view;nativeRedo.keyEquivalentModifierMask=NSEventModifierFlagCommand|NSEventModifierFlagShift;
    [editMenu addItem:NSMenuItem.separatorItem];
    NSMenuItem *nativeCut=[editMenu addItemWithTitle:@"剪切" action:@selector(cut:) keyEquivalent:@"x"];nativeCut.target=view;
    NSMenuItem *nativeCopy=[editMenu addItemWithTitle:@"复制" action:@selector(copy:) keyEquivalent:@"c"];nativeCopy.target=view;
    NSMenuItem *nativePaste=[editMenu addItemWithTitle:@"粘贴" action:@selector(paste:) keyEquivalent:@"v"];nativePaste.target=view;
    [editMenu addItem:NSMenuItem.separatorItem];NSMenuItem *nativeAll=[editMenu addItemWithTitle:@"全选" action:@selector(selectAll:) keyEquivalent:@"a"];nativeAll.target=view;
    self.shortcutMonitor=[NSEvent addLocalMonitorForEventsMatchingMask:NSEventMaskKeyDown handler:^NSEvent*(NSEvent *event){
        ConsoleHost *host=weakHost;
        if(host&&(event.window==host.window||NSApp.keyWindow==host.window)&&(WorkspaceClipboardShortcut(event)||WorkspaceControlShortcutKey(event))){
            [host.commandShortcutKeys addIndex:event.keyCode];[host.machineView performKeyEquivalent:event];return nil;
        }return event;
    }];
    NSMenuItem *inputItem=[[NSMenuItem alloc]initWithTitle:@"输入" action:NULL keyEquivalent:@""];[bar addItem:inputItem];NSMenu *inputMenu=[[NSMenu alloc]initWithTitle:@"输入"];inputItem.submenu=inputMenu;
    NSMenuItem *copy=[inputMenu addItemWithTitle:@"复制虚拟机中的选中内容" action:@selector(copyGuestClipboard:) keyEquivalent:@""];copy.target=self;
    NSMenuItem *paste=[inputMenu addItemWithTitle:@"粘贴到虚拟机" action:@selector(pasteGuestClipboard:) keyEquivalent:@""];paste.target=self;
#ifdef WORKSPACE_FILE_RECEIVER
    NSMenuItem *files=[inputMenu addItemWithTitle:@"打开文件管理器" action:@selector(openFileManager:) keyEquivalent:@""];files.target=self;
#endif
    NSMenuItem *sharing=[inputMenu addItemWithTitle:@"双向剪贴板…" action:@selector(show:) keyEquivalent:@""];sharing.target=self.controls;
    NSMenuItem *check=[inputMenu addItemWithTitle:@"打开输入检查页" action:@selector(openInputCheck:) keyEquivalent:@""];check.target=self;
    [inputMenu addItem:NSMenuItem.separatorItem];NSMenuItem *keypad=[inputMenu addItemWithTitle:@"恢复数字小键盘" action:@selector(restoreKeypad:) keyEquivalent:@""];keypad.target=self;
    NSMenuItem *trackpad=[inputMenu addItemWithTitle:@"触控板滚动方向与 Mac 一致" action:@selector(toggleTrackpadDirection:) keyEquivalent:@""];trackpad.target=self;trackpad.state=view.correctTrackpadDirection?NSControlStateValueOn:NSControlStateValueOff;
    NSMenuItem *speed=[inputMenu addItemWithTitle:@"鼠标滚轮速度" action:nil keyEquivalent:@""];self.wheelMenu=[[NSMenu alloc]initWithTitle:@"鼠标滚轮速度"];speed.submenu=self.wheelMenu;
    for(NSNumber *factor in @[@1,@2,@4,@8]){NSMenuItem *choice=[self.wheelMenu addItemWithTitle:[NSString stringWithFormat:@"%@×%@",factor,factor.intValue==1?@"（默认）":@""] action:@selector(changeWheelSpeed:) keyEquivalent:@""];choice.tag=factor.intValue;choice.target=self;choice.state=view.wheelMultiplier==factor.doubleValue?NSControlStateValueOn:NSControlStateValueOff;}
    if(!self.headless)[self.controls preparePanel];
    [self startControl];
    [self.vm startWithCompletionHandler:^(NSError *e){if(e){Log(e.localizedDescription);[NSApp terminate:nil];}else{
        Log(@"VM started: no network device; fixed console transport");
        [self scheduleClockCheck:1];
        if(!self.headless)[self.window orderFront:nil];
    }}];
}
- (BOOL)windowShouldClose:(NSWindow*)window {self.shuttingDown=YES;NSError *e=nil;[self.vm requestStopWithError:&e];return NO;}
- (NSApplicationTerminateReply)applicationShouldTerminate:(NSApplication*)sender {if(self.vm.state==VZVirtualMachineStateRunning){self.shuttingDown=YES;NSError *e=nil;[self.vm requestStopWithError:&e];return NSTerminateCancel;}return NSTerminateNow;}
- (void)guestDidStopVirtualMachine:(VZVirtualMachine*)vm {running=NO;Log(@"Guest stopped cleanly");[NSApp terminate:nil];}
- (void)virtualMachine:(VZVirtualMachine*)vm didStopWithError:(NSError*)error {running=NO;Log(error.localizedDescription);[NSApp terminate:nil];}
- (BOOL)applicationShouldHandleReopen:(NSApplication*)app hasVisibleWindows:(BOOL)flag {[self.window orderFront:nil];return YES;}
- (void)applicationWillTerminate:(NSNotification*)note {
    self.controls.incoming=nil;
    [self.controls.staged removeAllObjects];
    running=NO;close(self.controlFD);unlink([[rootPath stringByAppendingPathComponent:@"control.sock"]fileSystemRepresentation]);
    if([[NSFileManager defaultManager]fileExistsAtPath:[rootPath stringByAppendingPathComponent:@"ready.json"]]) {
        NSData *closed=[NSJSONSerialization dataWithJSONObject:@{@"allowed":@NO,@"valid_until_epoch":@0,@"reason":@"browser closed"} options:0 error:NULL];
        [closed writeToFile:[rootPath stringByAppendingPathComponent:@"bridge-lease.json"] atomically:YES];
        NSTask *task=[NSTask new];task.executableURL=[NSURL fileURLWithPath:@"/usr/bin/python3"];task.arguments=@[@"-I",[rootPath stringByAppendingPathComponent:@"vm-manager.py"],@"pause"];task.standardOutput=[NSFileHandle fileHandleWithNullDevice];task.standardError=[NSFileHandle fileHandleWithNullDevice];[task launchAndReturnError:NULL];
    }
}
@end
int main(int argc,const char **argv){@autoreleasepool{signal(SIGPIPE,SIG_IGN);rootPath=[NSHomeDirectory() stringByAppendingPathComponent:@"Library/Application Support/WorkspaceVM/isolated-vm"];WorkspaceApplication *app=WorkspaceApplication.sharedApplication;[app setActivationPolicy:NSApplicationActivationPolicyRegular];ConsoleHost *delegate=[ConsoleHost new];delegate.headless=argc>1&&strcmp(argv[1],"--headless")==0;app.delegate=delegate;[app run];}return 0;}
