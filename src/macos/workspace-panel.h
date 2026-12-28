#import "workspace-attachments.h"
#import "workspace-copy.h"
// Imported after rootPath. AppKit owns the pasteboard; no SPICE fallback.
static NSString *BaseFile(NSString *name) {
    return [rootPath.stringByDeletingLastPathComponent stringByAppendingPathComponent:name];
}
static BOOL IntegrationsLocked(void) {
    struct stat st;
    return !lstat(BaseFile(@"emergency.lock").fileSystemRepresentation,&st) || errno!=ENOENT;
}
static NSData *IntegrationEpoch(void) {
    return [NSData dataWithContentsOfFile:BaseFile(@"generation.json")] ?: [NSData data];
}
static BOOL ClipAllows(NSString *mode, NSString *direction) {
    return ([@[@"in",@"out"] containsObject:direction] &&
            ([mode isEqual:direction] || [mode isEqual:@"both"]));
}
static BOOL ClipSafe(NSString *kind, NSData *data, BOOL duplex) {
    if(!data.length || data.length>4*1024*1024)return NO;
    if([kind isEqual:@"png"])return data.length>=8 && !memcmp(data.bytes,"\x89PNG\r\n\x1a\n",8);
    if(![kind isEqual:@"text"] || memchr(data.bytes,0,data.length))return NO;
    NSString *text=[[NSString alloc]initWithData:data encoding:NSUTF8StringEncoding];
    if(duplex)return text!=nil;
    // Keep the previous policy only when paired with an older Guest.
    NSString *pattern=@"(?i)(-----BEGIN [^\\n]{0,40}PRIVATE KEY|"
        @"(authorization|cookie|password|passwd|api[_-]?key|token|secret)\\s*[\"']?\\s*[:=]|bearer\\s+\\S+|"
        @"(sk-|gh[pousr]_|github_pat_|xox[baprs]-)[\\w-]{8,}|(AKIA|ASIA)[A-Z0-9]{16}|"
        @"eyJ[\\w-]+\\.[\\w-]+\\.[\\w-]+|://[^/\\s]+:[^/\\s]+@)";
    return text && [text rangeOfString:pattern options:NSRegularExpressionSearch].location==NSNotFound;
}
static NSDictionary *RunPanel(NSArray *args) {
    NSTask *task=[NSTask new];
    task.executableURL=[NSURL fileURLWithPath:@"/usr/bin/python3"];
    task.arguments=[@[@"-IB",[rootPath stringByAppendingPathComponent:@"dashboard.py"]] arrayByAddingObjectsFromArray:args];
    NSPipe *pipe=[NSPipe pipe];task.standardOutput=pipe;
    task.standardInput=task.standardError=NSFileHandle.fileHandleWithNullDevice;
    if(![task launchAndReturnError:NULL])return nil;
    NSData *data=[pipe.fileHandleForReading readDataToEndOfFile];[task waitUntilExit];
    id reply=data.length?[NSJSONSerialization JSONObjectWithData:data options:0 error:NULL]:nil;
    return [reply isKindOfClass:NSDictionary.class]?reply:nil;
}
static void AuditEvent(NSString *op, NSString *result, NSString *reason) {
    static dispatch_queue_t queue;
    static dispatch_once_t once;
    dispatch_once(&once,^{queue=dispatch_queue_create("org.workspacevm.audit",DISPATCH_QUEUE_SERIAL);});
    dispatch_async(queue,^{@autoreleasepool{RunPanel(@[@"event",op,result,reason]);}});
}
static NSArray *PolicyStamp(void) {
    struct stat s;
    for(NSString *name in @[@"grants.json",@"permissions.json"]){
        if(lstat(BaseFile(name).fileSystemRepresentation,&s) || !S_ISREG(s.st_mode) ||
           s.st_uid!=getuid() || (s.st_mode&077) || s.st_nlink!=1 || s.st_size>65536)return nil;
    }
    NSData *raw=[NSData dataWithContentsOfFile:BaseFile(@"grants.json")];
    id grants=raw?[NSJSONSerialization JSONObjectWithData:raw options:0 error:NULL]:nil;
    if(![grants isKindOfClass:NSDictionary.class] || !grants[@"clipboard"])return nil;
    return @[@(s.st_ino).stringValue,@(s.st_ctimespec.tv_sec*1000000000LL+s.st_ctimespec.tv_nsec).stringValue,
             grants[@"clipboard"]];
}

@interface WorkspacePanel : NSObject
@property(strong) NSPanel *panel;
@property(strong) NSTextView *report;
@property(strong) NSTextField *status;
@property(strong) NSButton *unlock;
@property(strong) NSDictionary<NSString*,NSButton*> *startupButtons;
@property(copy) NSData *startupEpoch;
@property NSUInteger pendingStartup;
@property BOOL manualSSH;
@property NSUInteger clipboardAction;
@property NSUInteger snapshotNumber;
@property(weak) NSWindow *guestWindow;
@property NSUInteger messageNumber;
@property(strong) NSPipe *tx;
@property(strong) NSPipe *rx;
@property(copy) NSString *mode;
@property(copy) NSString *session;
@property(copy) NSArray *stamp;
@property NSInteger change;
@property NSTimeInterval readyUntil;
@property NSTimeInterval handshakeUntil;
@property(copy) NSData *epoch;
@property NSTimeInterval nextPing;
@property BOOL writing;
@property BOOL attachments;
@property BOOL fileCopy;
@property(strong) WorkspaceFileCopy *incoming;
@property(strong) NSMutableArray<WorkspaceStagedFiles*> *staged;
@property(strong) dispatch_queue_t fileQueue;
@property(strong) WorkspacePaste *paste;
- (void)tick;
- (void)refreshSharing;
- (void)run:(NSArray*)args;
- (void)finishPaste:(BOOL)success;
@property NSUInteger sequence;
@property(strong) dispatch_queue_t actions;
@end

@implementation WorkspacePanel
- (instancetype)init {
    if((self=[super init])){
        _tx=[NSPipe pipe];_rx=[NSPipe pipe];_mode=@"off";
        _actions=dispatch_queue_create("org.workspacevm.panel",DISPATCH_QUEUE_SERIAL);
        _staged=[NSMutableArray array];
        _fileQueue=dispatch_queue_create("org.workspacevm.clipboard.files",DISPATCH_QUEUE_SERIAL);
        int fd=_tx.fileHandleForWriting.fileDescriptor;
        fcntl(fd,F_SETFL,fcntl(fd,F_GETFL)|O_NONBLOCK);
    }
    return self;
}
- (BOOL)valid {
    return !IntegrationsLocked() && [self.epoch isEqual:IntegrationEpoch()] && [self.stamp isEqual:PolicyStamp()];
}
- (NSString*)activeMode {
    return self.readyUntil>NSProcessInfo.processInfo.systemUptime && self.valid?self.mode:@"off";
}
- (void)transmit:(NSDictionary*)message {
    if(self.writing)return;
    self.writing=YES;
    NSString *ticket=self.session;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY,0),^{@autoreleasepool{
        NSMutableData *frame=[[NSJSONSerialization dataWithJSONObject:message options:0 error:NULL]mutableCopy];
        [frame appendBytes:"\n" length:1];
        int fd=self.tx.fileHandleForWriting.fileDescriptor;
        NSUInteger offset=0;
        double until=NSProcessInfo.processInfo.systemUptime+3;
        while(offset<frame.length && NSProcessInfo.processInfo.systemUptime<until){
            if(![self.session isEqual:ticket] || !self.valid)break;
            struct pollfd p={fd,POLLOUT,0};
            if(poll(&p,1,100)<=0)continue;
            ssize_t count=write(fd,(const char*)frame.bytes+offset,MIN(4096,frame.length-offset));
            if(count>0)offset+=count;
            else if(errno!=EAGAIN && errno!=EINTR)break;
        }
        if(offset && offset<frame.length)write(fd,"\n",1);
        if(message[@"data"] && !message[@"paste"])AuditEvent(@"send",offset==frame.length?@"ok":@"failed",offset==frame.length?@"none":@"cancelled");
        dispatch_async(dispatch_get_main_queue(),^{
            self.writing=NO;
            if(self.incoming && !self.incoming.requested)[self tick];
            if(!self.paste)return;
            if([message[@"paste"]isEqual:self.paste.identifier] && offset!=frame.length)
                [self finishPaste:NO];
            else [self tick];
        });
    }});
}
- (void)finishPaste:(BOOL)success {
    WorkspacePaste *paste=self.paste;
    if(!paste)return;
    self.paste=nil;
    BOOL ok=success && paste.sent && paste.current() && [self.session isEqual:paste.ticket] &&
        ClipAllows(self.activeMode,@"out") && NSProcessInfo.processInfo.systemUptime<paste.deadline;
    AuditEvent(@"send",ok?@"ok":@"failed",ok?@"none":@"cancelled");
    paste.completion(ok);
}
- (void)disable {
    self.incoming=nil;self.fileCopy=NO;
    self.attachments=NO;
    [self finishPaste:NO];
    BOOL connected=self.session!=nil;
    self.mode=@"off";self.session=nil;self.stamp=nil;self.epoch=nil;self.readyUntil=0;self.handshakeUntil=0;
    if(connected && !self.writing){
        NSData *message=[[NSString stringWithFormat:@"{\"v\":2,\"id\":\"%@\",\"mode\":\"off\"}\n",
                          NSUUID.UUID.UUIDString]dataUsingEncoding:NSUTF8StringEncoding];
        write(self.tx.fileHandleForWriting.fileDescriptor,message.bytes,message.length);
    }
}
- (BOOL)expired {
    double now=NSProcessInfo.processInfo.systemUptime;
    return (self.readyUntil>0 && self.readyUntil<=now) || (self.handshakeUntil>0 && self.handshakeUntil<=now);
}
- (void)handshake {
    // Reconnect only the current grant. Never reuse old data or acknowledgements.
    self.incoming=nil;self.fileCopy=NO;self.attachments=NO;
    self.readyUntil=0;
    self.session=NSUUID.UUID.UUIDString;
    self.handshakeUntil=NSProcessInfo.processInfo.systemUptime+5;
    self.nextPing=0;
    [self finishPaste:NO];
}
- (NSPasteboard*)board {return NSPasteboard.generalPasteboard;}
- (NSInteger)clipboardRevision {return self.board.changeCount;}
- (BOOL)currentCopy:(WorkspaceFileCopy*)job {
    return self.fileCopy && self.incoming==job && [self.activeMode isEqual:@"both"] &&
        [job.ticket isEqual:self.session] && !self.paste && job.revision==self.clipboardRevision &&
        NSProcessInfo.processInfo.systemUptime<job.deadline;
}
- (void)requestFileCopy:(BOOL (^)(void))trigger {
    self.incoming=nil;
    if(!self.fileCopy || ![self.activeMode isEqual:@"both"]){
        trigger();
        return;
    }
    WorkspaceFileCopy *job=[WorkspaceFileCopy new];
    job.identifier=NSUUID.UUID.UUIDString;job.ticket=self.session;
    job.revision=self.clipboardRevision;
    job.deadline=NSProcessInfo.processInfo.systemUptime+3;
    job.sendCopyKey=trigger;
    self.incoming=job;
    [self tick];
}
- (void)fileMessage:(NSString*)message {
    self.status.stringValue=message;
    NSWindow *window=self.guestWindow;
    if(!window)return;
    NSUInteger number=++self.messageNumber;
    window.subtitle=message;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW,4*NSEC_PER_SEC),dispatch_get_main_queue(),^{
        if(self.messageNumber==number && [window.subtitle isEqual:message])window.subtitle=@"";
    });
}
- (void)fileResult:(BOOL)ok {
    self.incoming=nil;
    [self fileMessage:ok?@"文件已复制，可在 Mac 按 ⌘V 粘贴":@"文件未复制，请检查类型、数量和大小"];
    AuditEvent(@"receive",ok?@"ok":@"failed",ok?@"none":@"invalid");
}
- (void)receiveFile:(NSDictionary*)msg {
    WorkspaceFileCopy *job=self.incoming;
    if(!job || ![job.identifier isEqual:msg[@"copy"]])return;
    if(![self currentCopy:job]){self.incoming=nil;return;}
    if(![job accept:msg]){[self fileResult:NO];return;}
    if([msg[@"step"]isEqual:@"begin"])[self fileMessage:@"正在复制文件到 Mac…"];
    if(!job.complete)return;
    NSUInteger bytes=job.size;
    for(WorkspaceStagedFiles *files in self.staged)bytes+=files.size;
    if(self.staged.count>=12 || bytes>128*1024*1024){[self fileResult:NO];return;}
    dispatch_async(self.fileQueue,^{@autoreleasepool{
        WorkspaceStagedFiles *files=[job stage];
        dispatch_async(dispatch_get_main_queue(),^{
            if(self.incoming!=job)return;
            if(![self currentCopy:job]){self.incoming=nil;return;}
            if(!files){[self fileResult:NO];return;}
            NSPasteboard *board=self.board;
            if(board.changeCount!=job.revision){self.incoming=nil;return;}
            NSInteger owned=[board prepareForNewContentsWithOptions:NSPasteboardContentsCurrentHostOnly];
            BOOL ok=board.changeCount==owned && [board writeObjects:files.urls];
            if(ok){
                self.change=board.changeCount;
                [self.staged addObject:files];
            }
            [self fileResult:ok];
        });
    }});
}
- (void)tick {
    double now=NSProcessInfo.processInfo.systemUptime;
    while(self.staged.count && self.staged.firstObject.expires<=now)[self.staged removeObjectAtIndex:0];
    if([self.mode isEqual:@"off"])return;
    if(!self.valid){[self disable];self.status.stringValue=@"授权已变化，剪贴板关闭";return;}
    if(self.expired){
        [self handshake];
        self.status.stringValue=@"正在重连剪贴板，传输已暂停";
    }
    if(self.paste && (!self.paste.current() || !self.attachments ||
       ![self.paste.ticket isEqual:self.session] || !ClipAllows(self.activeMode,@"out") ||
       NSProcessInfo.processInfo.systemUptime>=self.paste.deadline))[self finishPaste:NO];
    if(self.incoming && ![self currentCopy:self.incoming]){
        if(self.incoming.items)[self fileMessage:@"复制已中断，Mac 剪贴板未更新"];
        self.incoming=nil;
    }
    if(self.writing)return;
    if([self.mode isEqual:@"in"] && self.readyUntil>0)self.change=self.clipboardRevision;
    if(self.nextPing<=now){
        self.nextPing=now+2;
        [self transmit:@{@"v":@2,@"mode":self.mode,@"id":self.session,@"fileCopy":@1}];
        return;
    }
    if(self.incoming && !self.incoming.requested){
        self.incoming.requested=YES;
        [self transmit:@{@"v":@2,@"id":self.session,@"copy":self.incoming.identifier,@"step":@"arm"}];
        return;
    }
    if(self.incoming)return;
    if(self.paste){
        NSDictionary *frame=[self.paste nextFrame];
        if(frame)[self transmit:frame];
        return;
    }
    if(!ClipAllows(self.activeMode,@"out"))return;
    NSPasteboard *board=self.board;
    if(board.changeCount==self.change)return;
    self.change=board.changeCount;
    if([board.types containsObject:NSPasteboardTypeFileURL])return;
    if(PrivatePasteboard(board)){
        AuditEvent(@"send",@"denied",@"sensitive");return;
    }
    BOOL image=HasImage(board);
    NSString *kind=image?@"png":@"text";
    NSData *data=image?ClipboardPNG(board):[[board stringForType:NSPasteboardTypeString]dataUsingEncoding:NSUTF8StringEncoding];
    if(!data || board.changeCount!=self.change)return;
    if(!ClipSafe(kind,data,self.fileCopy)){
        AuditEvent(@"send",@"denied",@"invalid");self.status.stringValue=@"自动共享未完成，请检查格式和大小";return;
    }
    if(ClipAllows(self.activeMode,@"out"))
        [self transmit:@{@"v":@2,@"id":self.session,@"kind":kind,@"data":[data base64EncodedStringWithOptions:0]}];
}
- (void)receive:(NSDictionary*)msg {
    if(![msg isKindOfClass:NSDictionary.class] || ![msg[@"v"] isEqual:@2] ||
       ![self.session isEqual:msg[@"id"]] || !self.valid)return;
    if(self.expired){[self tick];return;}
    if(msg[@"copy"]){[self receiveFile:msg];return;}
    if(msg[@"paste"]){
        if([msg[@"paste"]isEqual:self.paste.identifier] && (self.paste.sent || [msg[@"staged"]isEqual:@NO]))
            [self finishPaste:[msg[@"staged"]isEqual:@YES]];
        return;
    }
    if([msg[@"ready"]isEqual:@YES]){
        self.attachments=[msg[@"attachments"]isEqual:@1];
        self.fileCopy=[self.mode isEqual:@"both"] && FileInteger(msg[@"fileCopy"],1) &&
                      [msg[@"fileCopy"]isEqual:@1];
        if(!self.fileCopy)self.incoming=nil;
        if(!self.readyUntil){
            // Changes while disconnected are never replayed as automatic clipboard traffic.
            self.change=self.clipboardRevision;
            self.handshakeUntil=0;
            self.status.stringValue=self.fileCopy && self.attachments?@"剪贴板已连接 · 文件可双向复制":@"剪贴板已连接 · 请检查组件版本";
            if(self.panel.visible)[self refreshSharing];
        }
        self.readyUntil=NSProcessInfo.processInfo.systemUptime+5;return;
    }
    if(self.paste)return;
    self.incoming=nil;
    if(!ClipAllows(self.activeMode,@"in")){AuditEvent(@"receive",@"denied",@"policy");return;}
    NSString *kind=msg[@"kind"],*encoded=msg[@"data"];
    NSData *data=[encoded isKindOfClass:NSString.class]?[[NSData alloc]initWithBase64EncodedString:encoded options:0]:nil;
    if(!ClipSafe(kind,data,self.fileCopy)){
        AuditEvent(@"receive",@"denied",@"invalid");self.status.stringValue=@"自动共享未完成，请检查格式和大小";return;
    }
    NSPasteboard *board=self.board;
    if(board.changeCount!=self.change){
        if(!ClipAllows(self.mode,@"out"))self.change=board.changeCount;
        AuditEvent(@"receive",@"denied",@"stale");return;
    }
    NSPasteboardItem *item=[NSPasteboardItem new];
    if(![item setData:data forType:[kind isEqual:@"text"]?NSPasteboardTypeString:NSPasteboardTypePNG])return;
    [board clearContents];
    BOOL ok=[board writeObjects:@[item]];self.change=board.changeCount;
    AuditEvent(@"receive",ok?@"ok":@"failed",ok?@"none":@"unavailable");
}
- (void)start {
    NSMutableData *buffer=[NSMutableData data];
    __weak WorkspacePanel *weakPanel=self;
    self.rx.fileHandleForReading.readabilityHandler=^(NSFileHandle *handle){
        NSData *chunk=handle.availableData;
        if(!chunk.length){handle.readabilityHandler=nil;return;}
        [buffer appendData:chunk];
        if(buffer.length>6*1024*1024){[buffer setLength:0];return;}
        for(;;){
            const char *nl=memchr(buffer.bytes,'\n',buffer.length);
            if(!nl)return;
            NSUInteger n=nl-(const char*)buffer.bytes;
            NSData *line=[buffer subdataWithRange:NSMakeRange(0,n)];
            [buffer replaceBytesInRange:NSMakeRange(0,n+1) withBytes:NULL length:0];
            id msg=[NSJSONSerialization JSONObjectWithData:line options:0 error:NULL];
            if(msg)dispatch_sync(dispatch_get_main_queue(),^{[weakPanel receive:msg];});
        }
    };
    NSTimer *heartbeat=[NSTimer timerWithTimeInterval:.35 repeats:YES block:^(__unused NSTimer *timer){[weakPanel tick];}];
    [NSRunLoop.mainRunLoop addTimer:heartbeat forMode:NSRunLoopCommonModes];
}
- (NSDictionary*)request:(NSArray*)args {return RunPanel(args);}
- (void)armStartup {
    if(!IntegrationsLocked() && [NSFileManager.defaultManager fileExistsAtPath:BaseFile(@"startup.json")])
        self.startupEpoch=IntegrationEpoch();
}
- (void)startSharing {
    // The first clock acknowledgement proves the maintenance channel is up.
    // Further clock syncs, wake and network resume must not repeat a startup grant.
    NSData *epoch=self.startupEpoch;
    self.startupEpoch=nil;
    if(!epoch || IntegrationsLocked() || ![epoch isEqual:IntegrationEpoch()])return;
    if(!self.manualSSH)[self run:@[@"startup",@"ssh"]];
    if(!self.clipboardAction)[self run:@[@"startup",@"clipboard"]];
}
- (void)refreshSharing {
    NSUInteger number=++self.snapshotNumber;
    dispatch_async(self.actions,^{
        NSDictionary *reply=[self request:@[@"sharing"]];
        dispatch_async(dispatch_get_main_queue(),^{
            if(number!=self.snapshotNumber)return;
            BOOL locked=IntegrationsLocked();
            self.unlock.hidden=!locked;
            self.report.string=reply[@"text"]?:@"无法读取共享状态";
            NSDictionary *flags=reply[@"startup"];
            for(NSString *key in self.startupButtons){
                NSButton *box=self.startupButtons[key];
                BOOL valid=[flags isKindOfClass:NSDictionary.class] && [flags[key]isKindOfClass:NSNumber.class];
                box.enabled=valid && !locked;
                box.state=valid && [flags[key]boolValue]?NSControlStateValueOn:NSControlStateValueOff;
            }
        });
    });
}
- (void)run:(NSArray*)args {
    NSString *action=args.firstObject;
    if([action isEqual:@"sharing"]){[self refreshSharing];return;}
    BOOL automatic=[action isEqual:@"startup"];
    BOOL clipboard=[(automatic?args.lastObject:action)isEqual:@"clipboard"];
    if(automatic)self.pendingStartup++;
    else {
        if([action isEqual:@"ssh"])self.manualSSH=YES;
        if(clipboard){self.clipboardAction++;[self disable];}
        self.sequence++;
        self.status.stringValue=@"处理中…";
    }
    NSUInteger seq=self.sequence, clipAction=self.clipboardAction;
    NSData *epoch=IntegrationEpoch();
    dispatch_async(self.actions,^{
        NSDictionary *reply=[epoch isEqual:IntegrationEpoch()]?[self request:args]:nil;
        dispatch_async(dispatch_get_main_queue(),^{
            if(automatic)self.pendingStartup--;
            BOOL ok=[reply[@"ok"]isEqual:@YES];
            BOOL start=clipboard && ![args.lastObject isEqual:@"off"] && ![reply[@"skipped"]boolValue];
            // An unrelated refresh or SSH click cannot swallow a successful clipboard grant.
            // A later clipboard decision, revocation or lock always takes precedence.
            if(ok && start && clipAction==self.clipboardAction){
                self.epoch=epoch;
                self.stamp=reply[@"stamp"];
                if(self.valid && [self.stamp.lastObject isKindOfClass:NSArray.class] &&
                   [[self.stamp.lastObject lastObject] isEqual:@"both"]){
                    self.mode=@"both";
                    [self handshake];
                }else{
                    [self disable];
                    ok=NO;
                }
            }
            if(!automatic && seq==self.sequence){
                self.status.stringValue=ok?(start?@"等待剪贴板连接":@"已完成"):@"未完成";
                if(!ok){
                    ++self.snapshotNumber;
                    self.report.string=reply[@"text"]?:@"授权已变化，请刷新状态";
                    self.unlock.hidden=!IntegrationsLocked();
                    if(![action isEqual:@"autostart"])return;
                }
            }
            if(self.panel.visible && !self.pendingStartup)[self refreshSharing];
        });
    });
}
- (void)choose:(NSButton*)sender {
    NSArray *args=[sender.identifier componentsSeparatedByString:@" "];
    if([args.firstObject isEqual:@"autostart"]){
        NSString *value=sender.state==NSControlStateValueOn?@"on":@"off";
        sender.enabled=NO;
        [self run:@[@"autostart",[NSString stringWithFormat:@"%@-%@",args.lastObject,value]]];
    }else [self run:args];
}
- (void)preparePanel {
    if(self.panel)return;
    self.panel=[[NSPanel alloc]initWithContentRect:NSMakeRect(0,0,486,252)
        styleMask:NSWindowStyleMaskTitled|NSWindowStyleMaskClosable backing:NSBackingStoreBuffered defer:NO];
    self.panel.title=@"SSH 与双向剪贴板";
    self.panel.releasedWhenClosed=NO;[self.panel center];
    NSView *view=self.panel.contentView;
    NSMutableDictionary *boxes=[NSMutableDictionary dictionary];
    NSArray *rows=@[
        @[@"SSH",@"ssh",@"开启 SSH",@"on",@"关闭 SSH"],
        @[@"剪贴板",@"clipboard",@"开启双向共享",@"both",@"关闭共享"]];
    CGFloat y=202;
    for(NSArray *row in rows){
        NSTextField *title=[NSTextField labelWithString:row[0]];
        title.frame=NSMakeRect(22,y+5,68,20);
        title.font=[NSFont boldSystemFontOfSize:14];[view addSubview:title];
        for(NSUInteger i=0;i<2;i++){
            NSButton *button=[NSButton buttonWithTitle:(i?row[4]:row[2]) target:self action:@selector(choose:)];
            button.identifier=[NSString stringWithFormat:@"%@ %@",row[1],i?@"off":row[3]];
            button.frame=NSMakeRect(91+116*i,y,114,32);[view addSubview:button];
        }
        NSButton *box=[NSButton checkboxWithTitle:@"启动时开启" target:self action:@selector(choose:)];
        box.identifier=[@"autostart " stringByAppendingString:row[1]];
        box.enabled=NO;box.frame=NSMakeRect(349,y+5,118,22);
        boxes[row[1]]=box;[view addSubview:box];
        y-=40;
    }
    self.startupButtons=boxes;
    NSTextField *note=[NSTextField labelWithString:@"取消勾选不会撤销已有授权。要立即停用，请点关闭。"];
    note.textColor=NSColor.secondaryLabelColor;note.frame=NSMakeRect(22,130,444,22);[view addSubview:note];
    self.report=[[NSTextView alloc]initWithFrame:NSMakeRect(22,56,442,68)];
    self.report.editable=NO;self.report.drawsBackground=NO;
    self.report.textContainerInset=NSMakeSize(0,4);self.report.font=[NSFont systemFontOfSize:13];
    [view addSubview:self.report];
    NSButton *refresh=[NSButton buttonWithTitle:@"刷新状态" target:self action:@selector(choose:)];
    refresh.identifier=@"sharing";refresh.frame=NSMakeRect(17,14,94,32);[view addSubview:refresh];
    self.unlock=[NSButton buttonWithTitle:@"解除旧版锁定" target:self action:@selector(choose:)];
    self.unlock.identifier=@"restore";self.unlock.hidden=YES;
    self.unlock.frame=NSMakeRect(115,14,126,32);[view addSubview:self.unlock];
    self.status=[NSTextField labelWithString:@""];self.status.frame=NSMakeRect(242,19,222,20);
    self.status.alignment=NSTextAlignmentRight;[view addSubview:self.status];
}
- (void)show:(id)sender {
    [self preparePanel];
    self.unlock.hidden=!IntegrationsLocked();
    [self.panel makeKeyAndOrderFront:nil];[self refreshSharing];
}
@end
