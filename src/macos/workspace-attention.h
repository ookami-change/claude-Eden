// Each byte on this dedicated, Guest-to-Mac port is one v1 event. No payload.
static BOOL WorkspaceCompletionBytes(NSData *data) {
    const unsigned char *bytes=data.bytes;
    if(!data.length)return NO;
    for(NSUInteger i=0;i<data.length;i++)if(bytes[i]!='D')return NO;
    return YES;
}

@interface WorkspaceAttention : NSObject
@property BOOL enabled;
@property BOOL pending;
@property NSTimeInterval nextBounce;
@property(copy) void (^show)(BOOL);
- (void)completedAt:(NSTimeInterval)now inBackground:(BOOL)background available:(BOOL)available;
- (void)clear;
@end

@implementation WorkspaceAttention
- (void)completedAt:(NSTimeInterval)now inBackground:(BOOL)background available:(BOOL)available {
    if(!self.enabled || !background || !available || now<self.nextBounce)return;
    self.nextBounce=now+5;
    self.pending=YES;
    self.show(YES);
}
- (void)clear {
    if(self.pending)self.show(NO);
    self.pending=NO;
    self.nextBounce=0;
}
@end
